#!/usr/bin/env python3
"""Local-only web interface for f*ck_data_brokers.

    python fdb_ui.py

The server binds to 127.0.0.1 only.  The access token is generated for this
process and placed in the URL fragment printed at startup.  Nothing is sent
to a third party by the UI itself.
"""
import argparse
import ipaddress
import json
import logging
import os
import secrets
import signal
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

import fuck_data_brokers as fdb
import fdb_ui_service as service

UI_ROOT = Path(__file__).resolve().parent
STATIC_ROOT = UI_ROOT / 'ui'
STATIC_FILES = {
    'styles.css': ('ui/static/styles.css', 'text/css; charset=utf-8'),
    'favicon.svg': ('ui/static/favicon.svg', 'image/svg+xml'),
    'js/app.js': ('ui/static/js/app.js', 'text/javascript; charset=utf-8'),
    'js/api.js': ('ui/static/js/api.js', 'text/javascript; charset=utf-8'),
    'js/i18n.js': ('ui/static/js/i18n.js', 'text/javascript; charset=utf-8'),
    'js/ui.js': ('ui/static/js/ui.js', 'text/javascript; charset=utf-8'),
    'js/views.js': ('ui/static/js/views.js', 'text/javascript; charset=utf-8'),
}
READ_ONLY_POSTS = {'/api/replies/classify', '/api/requests/preview'}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; "
       "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
MAX_BODY = 1024 * 1024


def env_int(name, default, low=0, high=10 ** 9):
    try:
        value = int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def setup_logging(path):
    logger = logging.getLogger('fdb_ui')
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if path:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
        handler = RotatingFileHandler(str(target), maxBytes=2 * 1024 * 1024, backupCount=3, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    else:
        logger.addHandler(logging.NullHandler())
    return logger


class AutoScheduler(threading.Thread):
    """Run the CLI-equivalent routine from inside the web server.

    The scheduled pass refreshes the public broker list, writes the next
    letters, prepares forms and reminders, and rebuilds the CLI pages. It never
    sends an email and never reads a mailbox. A Docker deployment can therefore
    use it without an external cron daemon.
    """

    def __init__(self, ui_service, interval, limit, initial_delay, logger):
        super().__init__(name='fdb-auto-scheduler', daemon=True)
        self.service = ui_service
        self.interval = max(60, int(interval))
        self.limit = max(1, min(100, int(limit)))
        self.initial_delay = max(0, int(initial_delay))
        self.logger = logger
        self.stop_event = threading.Event()
        self.next_run = time.time() + self.initial_delay
        self.last_result = {}
        self.last_error = ''

    def run(self):
        if self.stop_event.wait(self.initial_delay):
            return
        while not self.stop_event.is_set():
            self.next_run = time.time() + self.interval
            try:
                result = self.service.routine({'limit': self.limit})
                self.last_result = {
                    'new_brokers': result.get('new_brokers', 0),
                    'letters_written': result.get('letters_written', 0),
                    'forms_waiting': result.get('forms_waiting', 0),
                    'reminders_written': result.get('reminders_written', 0),
                    'complaints_ready': result.get('complaints_ready', 0),
                    'waiting_to_send': result.get('waiting_to_send', 0),
                }
                self.last_error = ''
                self.logger.info(
                    'Scheduled routine: new_brokers=%s letters=%s forms_waiting=%s reminders=%s complaints=%s waiting=%s',
                    self.last_result['new_brokers'], self.last_result['letters_written'],
                    self.last_result['forms_waiting'], self.last_result['reminders_written'],
                    self.last_result['complaints_ready'], self.last_result['waiting_to_send'])
            except Exception as problem:
                self.last_error = (str(problem) or type(problem).__name__)[:240]
                self.logger.warning('Scheduled routine failed: %s', self.last_error)
            wait = self.interval
            if any(word in self.last_error.lower() for word in ('profile', 'setup', 'who you are')):
                wait = min(self.interval, 300)
            if self.stop_event.wait(wait):
                break

    def stop(self):
        self.stop_event.set()

    def info(self):
        return {
            'enabled': True,
            'interval_seconds': self.interval,
            'limit': self.limit,
            'initial_delay_seconds': self.initial_delay,
            'next_run': int(self.next_run),
            'last_result': self.last_result,
            'last_error': self.last_error,
        }


class UiHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        error = __import__('sys').exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class UiHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'fdb-ui/' + service.UI_VERSION
    sys_version = ''

    # ---------------------------------------------------------------- server plumbing

    def log_message(self, fmt, *args):
        path = str(self.path).split('?', 1)[0]
        logger = getattr(self.server, 'logger', None)
        if not logger:
            return
        has_file = any(not isinstance(handler, logging.NullHandler) for handler in logger.handlers)
        if getattr(self.server, 'verbose', False) or has_file:
            logger.info('%s %s', self.command, path)

    def _send_common_headers(self, content_type, length, extra=None):
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Opener-Policy', 'same-origin')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
        self.send_header('Content-Security-Policy', CSP)
        for key, value in (extra or {}).items():
            self.send_header(key, value)

    def _send_json(self, payload, status=200):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self._send_common_headers('application/json; charset=utf-8', len(data))
        self.end_headers()
        if self.command == 'HEAD':
            return
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_bytes(self, data, content_type, status=200, extra=None):
        self.send_response(status)
        self._send_common_headers(content_type, len(data), extra)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error(self, status, code, message, detail=None, field=None):
        self._send_json({'error': {'code': code, 'message': message, 'detail': detail, 'field': field}}, status)

    def _serve_file(self, relative, content_type):
        target = UI_ROOT / relative
        try:
            data = target.read_bytes()
        except OSError:
            self._send_error(404, 'not_found', 'Fichier introuvable.')
            return
        self._send_bytes(data, content_type)

    def _serve_index(self):
        self._serve_file('ui/index.html', 'text/html; charset=utf-8')

    # ---------------------------------------------------------------- security

    def _check_host(self):
        host = str(self.headers.get('Host') or '').lower()
        if not host:
            raise service.UiError('En-tête Host absent.', 'bad_host', 400)
        allowed = getattr(self.server, 'allowed_hosts', set())
        if host not in allowed:
            raise service.UiError('Hôte non autorisé. Utilisez 127.0.0.1 ou localhost.', 'bad_host', 421)

    def _check_token(self, path):
        if path == '/api/health':
            return
        token = str(self.headers.get('X-FDB-Token') or '')
        expected = getattr(self.server, 'token', '')
        if not token.isascii() or not expected or not secrets.compare_digest(token, expected):
            raise service.UiError("Jeton d'accès invalide. Utilisez l'URL affichée dans le terminal.", 'unauthorized', 401)

    def _check_origin(self, method):
        if method == 'GET':
            return
        origin = str(self.headers.get('Origin') or '')
        if origin and origin not in getattr(self.server, 'allowed_origins', set()):
            raise service.UiError('Origine non autorisée.', 'forbidden_origin', 403)

    def _read_json(self):
        length = self.headers.get('Content-Length')
        if length is None:
            raise service.UiError('Corps de requête sans Content-Length.', 'length_required', 411)
        try:
            length = int(length)
        except ValueError:
            raise service.UiError('Content-Length invalide.', 'bad_length', 400)
        if length < 0:
            raise service.UiError('Content-Length invalide.', 'bad_length', 400)
        if length > MAX_BODY:
            raise service.UiError('Corps de requête trop volumineux.', 'payload_too_large', 413)
        if length == 0:
            return {}
        ctype = str(self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        if ctype and ctype != 'application/json':
            raise service.UiError('Le corps doit être du JSON.', 'unsupported_media_type', 415)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise service.UiError('JSON invalide.', 'invalid_json', 400)
        if not isinstance(payload, dict):
            raise service.UiError('Le corps JSON doit être un objet.', 'invalid_json', 400)
        return payload

    # ---------------------------------------------------------------- methods

    def do_GET(self):
        self._handle('GET')

    def do_HEAD(self):
        self._handle('HEAD')

    def do_POST(self):
        self._handle('POST')

    def do_PUT(self):
        self._handle('PUT')

    def do_DELETE(self):
        self._send_error(405, 'method_not_allowed', 'Méthode non autorisée.')

    def do_OPTIONS(self):
        self._send_error(405, 'method_not_allowed', 'Méthode non autorisée.')

    def _handle(self, method):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            self._check_host()
            if path.startswith('/api/'):
                self._check_token(path)
                self._check_origin(method)
                if (method not in ('GET', 'HEAD') and path not in READ_ONLY_POSTS
                        and getattr(self.server, 'read_only', False)):
                    raise service.UiError("L'interface est en lecture seule.", 'read_only', 403)
            if method == 'GET':
                self._route_get(path, parsed.query)
            elif method == 'HEAD':
                self._route_head(path)
            elif method == 'POST':
                self._route_post(path, self._read_json())
            elif method == 'PUT':
                self._route_put(path, self._read_json())
            else:
                raise service.UiError('Méthode non autorisée.', 'method_not_allowed', 405)
        except service.UiError as problem:
            self._send_error(problem.status, problem.code, problem.message, problem.detail, problem.field)
        except fdb.Oops as problem:
            raw = str(problem)
            code, status = self._oops_status(raw)
            self._send_error(status, code, self._oops_message(raw), raw)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as problem:  # keep the server alive; never show a traceback to the browser
            logger = getattr(self.server, 'logger', None)
            if logger:
                logger.exception('Unhandled request error: %s', type(problem).__name__)
            else:
                traceback.print_exc()
            self._send_error(500, 'internal_error', "Une erreur interne est survenue.", str(problem))

    def _oops_message(self, message):
        replacements = {
            'Tell me who you are first': "Renseignez d'abord votre profil (nom, e-mail, juridiction).",
            'Use your full legal name, first and last': 'Indiquez votre nom légal complet, prénom et nom.',
            'That does not look like an email address': "Cette adresse e-mail n'est pas valide.",
            'The other email has to be different from the first one': 'La seconde adresse e-mail doit être différente de la première.',
            'Where you live must be one of': 'Choisissez une juridiction dans la liste.',
            'A broker needs a name and a privacy email address': "Un courtier a besoin d'un nom et d'une adresse e-mail de confidentialité.",
            'That reply is empty': 'La réponse est vide. Collez ce que le courtier a écrit.',
            'cannot tell which request': "Je n'arrive pas à identifier la demande. Précisez la référence req-….",
            'No request with reference': "Aucune demande ne correspond à cette référence.",
            'That letter has not been sent yet': "Cette lettre n'a pas encore été envoyée.",
            'not waiting on a form': "Cette demande n'attend pas de formulaire.",
            'No privacy law backs this request': "Aucune loi ne soutient cette demande : il n'y a pas d'autorité à saisir.",
            'Your email provider refused that password': "Votre fournisseur a refusé le mot de passe. Utilisez un mot de passe d'application, pas votre mot de passe normal.",
        }
        for prefix, replacement in replacements.items():
            if prefix in message:
                return replacement
        return message

    def _oops_status(self, message):
        if 'Tell me who you are first' in message:
            return 'profile_required', 409
        if 'No request with reference' in message:
            return 'request_not_found', 404
        if 'That letter has not been sent yet' in message:
            return 'request_not_sent', 409
        if 'not waiting on a form' in message:
            return 'not_form', 409
        if 'A broker needs a name' in message:
            return 'broker_invalid', 400
        if 'Use your full legal name' in message or 'look like an email' in message or 'Where you live must be' in message:
            return 'profile_invalid', 400
        if 'That reply is empty' in message:
            return 'reply_empty', 400
        if 'cannot tell which request' in message:
            return 'reply_unresolved', 400
        return 'oops', 400

    # ---------------------------------------------------------------- routing

    def _query(self, query):
        values = urllib.parse.parse_qs(query, keep_blank_values=True)
        return {key: item[-1] if item else '' for key, item in values.items()}

    def _route_head(self, path):
        if path in ('/', '/index.html'):
            self.send_response(200)
            self._send_common_headers('text/html; charset=utf-8', 0)
            self.end_headers()
        elif path == '/api/health':
            self._send_json({'ok': True})
        else:
            self._send_error(404, 'not_found', 'Ressource introuvable.')

    def _route_get(self, path, query):
        if path in ('/', '/index.html'):
            self._serve_index()
            return
        if path == '/favicon.ico':
            self._send_error(404, 'not_found', 'Ressource introuvable.')
            return
        if path.startswith('/static/'):
            name = path[len('/static/'):]
            target = STATIC_FILES.get(name)
            if not target:
                self._send_error(404, 'not_found', 'Ressource introuvable.')
                return
            self._serve_file(target[0], target[1])
            return
        if path == '/api/health':
            self._send_json(self.server.service.health())
            return
        if path == '/api/meta':
            payload = self.server.service.meta()
            scheduler = getattr(self.server, 'scheduler', None)
            payload['scheduler'] = scheduler.info() if scheduler else {'enabled': False}
            self._send_json(payload)
            return
        if path == '/api/dashboard':
            self._send_json(self.server.service.dashboard())
            return
        if path == '/api/profile':
            self._send_json(self.server.service.profile_view())
            return
        if path == '/api/brokers':
            self._send_json(self.server.service.list_brokers(self._query(query)))
            return
        if path == '/api/platforms':
            self._send_json(self.server.service.platforms(self._query(query)))
            return
        if path == '/api/requests':
            self._send_json(self.server.service.list_requests(self._query(query)))
            return
        if path == '/api/send':
            self._send_json(self.server.service.send_view())
            return
        if path == '/api/forms':
            self._send_json(self.server.service.forms_view())
            return
        if path == '/api/replies/context':
            self._send_json(self.server.service.replies_context())
            return
        if path == '/api/learned':
            self._send_json(self.server.service.learned())
            return
        if path == '/api/inbox':
            self._send_json(self.server.service.inbox_view())
            return
        if path == '/api/state/export':
            data = self.server.service.export_state().encode('utf-8')
            self._send_bytes(data, 'application/json; charset=utf-8', 200, {
                'Content-Disposition': 'attachment; filename="fdb-state.json"',
                'Cache-Control': 'no-store',
            })
            return
        parts = [urllib.parse.unquote(part) for part in path.strip('/').split('/') if part]
        if len(parts) == 3 and parts[:2] == ['api', 'requests']:
            self._send_json(self.server.service.get_request(parts[2]))
            return
        self._send_error(404, 'not_found', 'Route introuvable.')

    def _route_post(self, path, payload):
        if path == '/api/replies/classify':
            self._send_json(self.server.service.classify_reply(payload))
            return
        if path == '/api/requests/preview':
            self._send_json(self.server.service.preview_generate(payload))
            return
        if path == '/api/brokers':
            self._send_json(self.server.service.add_broker(payload), 201)
            return
        if path == '/api/brokers/import':
            self._send_json(self.server.service.import_brokers(payload))
            return
        if path == '/api/brokers/skip':
            self._require_confirm(payload, 'skip_not_confirmed', "Confirmez l'exclusion des courtiers.")
            self._send_json(self.server.service.skip_brokers(payload))
            return
        if path == '/api/requests/generate':
            self._send_json(self.server.service.generate(payload))
            return
        if path == '/api/requests/mark-sent':
            if payload.get('all'):
                self._require_confirm(payload, 'mark_all_not_confirmed', "Confirmez le marquage de toutes les lettres.")
            self._send_json(self.server.service.mark_sent(payload))
            return
        if path == '/api/forms/generate':
            self._send_json(self.server.service.forms_generate(payload))
            return
        if path == '/api/send/smtp':
            self._require_confirm(payload, 'send_not_confirmed', "Confirmez l'envoi des lettres.")
            self._send_json(self.server.service.send_smtp(payload))
            return
        if path == '/api/replies':
            self._send_json(self.server.service.apply_reply(payload))
            return
        if path == '/api/inbox':
            self._require_confirm(payload, 'inbox_not_confirmed', 'Confirmez la lecture de votre boîte mail.')
            self._send_json(self.server.service.inbox(payload))
            return
        if path == '/api/mail/remove':
            self._require_confirm(payload, 'mail_remove_not_confirmed', 'Confirmez le retrait de ce suivi.')
            self._send_json(self.server.service.remove_mail(payload.get('ref', ''), payload.get('label', '')))
            return
        if path == '/api/state/backup':
            self._send_json(self.server.service.state_backup())
            return
        if path == '/api/teach':
            self._send_json(self.server.service.teach(payload))
            return
        if path == '/api/chase':
            self._send_json(self.server.service.chase())
            return
        if path == '/api/routine':
            self._send_json(self.server.service.routine(payload))
            return
        parts = [urllib.parse.unquote(part) for part in path.strip('/').split('/') if part]
        if len(parts) == 4 and parts[:2] == ['api', 'requests'] and parts[3] == 'noid':
            self._require_confirm(payload, 'noid_not_confirmed', "Confirmez le refus d'envoyer une pièce d'identité.")
            self._send_json(self.server.service.noid(parts[2]))
            return
        self._send_error(404, 'not_found', 'Route introuvable.')

    def _route_put(self, path, payload):
        if path == '/api/profile':
            self._send_json(self.server.service.save_profile(payload))
            return
        parts = [urllib.parse.unquote(part) for part in path.strip('/').split('/') if part]
        if len(parts) == 4 and parts[:2] == ['api', 'requests'] and parts[3] == 'draft':
            self._send_json(self.server.service.edit_draft(parts[2], payload))
            return
        if len(parts) == 4 and parts[:2] == ['api', 'mail']:
            self._send_json(self.server.service.edit_mail(parts[2], parts[3], payload))
            return
        self._send_error(404, 'not_found', 'Route introuvable.')

    def _require_confirm(self, payload, code, message):
        if not payload.get('confirm'):
            raise service.UiError(message, code, 400)


def make_server(ui_service, port=8765, host='127.0.0.1', verbose=False, read_only=False):
    bind_host = str(host or '127.0.0.1')
    httpd = UiHttpServer((bind_host, int(port)), UiHandler)
    actual_port = httpd.server_address[1]
    httpd.service = ui_service
    httpd.scheduler = None
    httpd.token = secrets.token_urlsafe(32)
    httpd.verbose = bool(verbose)
    httpd.read_only = bool(read_only or getattr(ui_service, 'read_only', False))
    httpd.allowed_hosts = {
        '127.0.0.1:%d' % actual_port,
        'localhost:%d' % actual_port,
    }
    httpd.allowed_origins = {
        'http://127.0.0.1:%d' % actual_port,
        'http://localhost:%d' % actual_port,
    }
    if bind_host not in ('127.0.0.1', 'localhost', '::1'):
        httpd.allowed_hosts.add('%s:%d' % (bind_host, actual_port))
        httpd.allowed_origins.add('http://%s:%d' % (bind_host, actual_port))
    if actual_port == 80:
        httpd.allowed_hosts.update({'127.0.0.1', 'localhost', bind_host})
        httpd.allowed_origins.update({'http://127.0.0.1', 'http://localhost', 'http://' + bind_host})
    for extra in str(os.environ.get('FDB_UI_ALLOWED_HOSTS') or '').split(','):
        extra = extra.strip()
        if not extra:
            continue
        if ':' not in extra:
            extra = '%s:%d' % (extra, actual_port)
        httpd.allowed_hosts.add(extra)
        httpd.allowed_origins.add('http://' + extra)
    public = str(os.environ.get('FDB_UI_PUBLIC_URL') or '').strip()
    if public:
        parsed = urllib.parse.urlsplit(public)
        if parsed.netloc:
            httpd.allowed_hosts.add(parsed.netloc)
            httpd.allowed_origins.add((parsed.scheme or 'http') + '://' + parsed.netloc)
        if parsed.hostname:
            httpd.allowed_hosts.add(parsed.hostname)
    return httpd


def _configure_environment(args):
    if args.home:
        home = Path(args.home).expanduser().resolve()
        if home.exists() and not home.is_dir():
            raise SystemExit("L'option --home doit pointer vers un dossier : %s" % home)
        os.environ['FDB_HOME'] = str(home)
    if args.smtp_host:
        os.environ['FDB_SMTP_HOST'] = args.smtp_host
    if args.smtp_port:
        os.environ['FDB_SMTP_PORT'] = str(args.smtp_port)
    if args.smtp_user:
        os.environ['FDB_SMTP_USER'] = args.smtp_user
    if args.imap_host:
        os.environ['FDB_IMAP_HOST'] = args.imap_host


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='fdb_ui',
        description="Interface locale pour f*ck_data_brokers. Tout reste sur cet ordinateur.",
    )
    parser.add_argument('--port', type=int, default=8765, help='port local (defaut : 8765)')
    parser.add_argument('--host', default='127.0.0.1', help="adresse IPv4 d'écoute (défaut : 127.0.0.1)")
    parser.add_argument('--allow-remote', action='store_true', help='autoriser une adresse non loopback')
    parser.add_argument('--public-url', default='', help='URL affichee (defaut : http://HOST:PORT/)')
    parser.add_argument('--no-browser', action='store_true', help="ne pas ouvrir le navigateur")
    parser.add_argument('--offline', action='store_true', help='liste livrée uniquement, pas de rafraîchissement ni SMTP')
    parser.add_argument('--read-only', action='store_true', help='consultation seule, aucune mutation')
    parser.add_argument('--home', default='', help='dossier FDB_HOME (defaut : ~/.fuck_data_brokers)')
    parser.add_argument('--smtp-host', default='', help='serveur SMTP pour cette session (FDB_SMTP_HOST)')
    parser.add_argument('--smtp-port', type=int, default=0, help='port SMTP pour cette session (FDB_SMTP_PORT)')
    parser.add_argument('--smtp-user', default='', help='utilisateur SMTP pour cette session (FDB_SMTP_USER)')
    parser.add_argument('--imap-host', default='', help='serveur IMAP pour cette session (FDB_IMAP_HOST)')
    parser.add_argument('--verbose', action='store_true', help='afficher les methodes et chemins, sans query string')
    parser.add_argument('--log-file', default=os.environ.get('FDB_UI_LOG') or '', help='fichier de log opérationnel persistant')
    parser.add_argument('--auto-interval', type=int, default=env_int('FDB_UI_AUTO_INTERVAL', 0), help='routine auto en secondes (0 = désactivée)')
    parser.add_argument('--auto-limit', type=int, default=env_int('FDB_UI_AUTO_LIMIT', 20, 1, 100), help='lettres par routine planifiée')
    parser.add_argument('--auto-initial-delay', type=int, default=env_int('FDB_UI_AUTO_INITIAL_DELAY', 60), help='délai avant la première routine planifiée')
    parser.add_argument('--version', action='store_true', help='afficher les versions')
    args = parser.parse_args(argv)
    if args.version:
        print('fdb_ui %s / fuck_data_brokers %s' % (service.UI_VERSION, fdb.VERSION))
        return 0
    if not 0 <= args.port <= 65535:
        print('Le port doit être compris entre 0 et 65535.')
        return 2
    try:
        bind_ip = ipaddress.ip_address(args.host)
    except ValueError:
        print("L'adresse d'écoute doit être une adresse IPv4 précise, par exemple 203.0.113.10.")
        return 2
    if bind_ip.version != 4:
        print("Cette version accepte une adresse IPv4 pour --host.")
        return 2
    if bind_ip.is_unspecified and not args.allow_remote:
        print("N'utilisez pas 0.0.0.0 sans --allow-remote : indiquez l'adresse IPv4 précise de l'hôte.")
        return 2
    if not bind_ip.is_loopback and not args.allow_remote:
        print("Une adresse non loopback expose l'interface au réseau. Ajoutez --allow-remote si c'est voulu.")
        return 2
    if not bind_ip.is_loopback:
        print()
        print("  ATTENTION : l'interface sera accessible sur le réseau local en HTTP non chiffré.")
        print("  Toute personne qui obtient l'URL avec le jeton peut lire et modifier vos données.")
        print("  N'utilisez qu'un réseau de confiance, ou préférez un tunnel SSH.")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
    if hasattr(os, 'umask'):
        os.umask(0o077)
    try:
        _configure_environment(args)
    except SystemExit as problem:
        print(problem)
        return 2
    logger = setup_logging(args.log_file)
    ui_service = service.UiService(offline=args.offline, read_only=args.read_only)
    try:
        httpd = make_server(ui_service, args.port, host=args.host, verbose=args.verbose, read_only=args.read_only)
    except OSError as problem:
        print("Impossible d'ouvrir le port %s : %s" % (args.port, problem))
        print('Essayez un autre port avec --port, ou fermez le programme qui utilise déjà ce port.')
        return 1
    httpd.logger = logger
    port = httpd.server_address[1]
    public = (args.public_url or ('http://%s:%d/' % (args.host, port))).rstrip('/')
    url = public + '/#t=' + urllib.parse.quote(httpd.token)
    print()
    print('  f*ck_data_brokers — interface locale')
    print('  État      : %s' % (fdb.home() / 'state.json'))
    print('  Écoute    : %s/' % public)
    print('  Accès     : %s' % url)
    if args.offline:
        print('  Mode      : hors ligne (liste livrée, SMTP désactivé)')
    if args.read_only:
        print('  Mode      : lecture seule')
    print('  Arrêt     : Ctrl+C')
    if args.auto_interval > 0:
        print('  Routine   : toutes les %d secondes (max %d lettres, sans envoi)' % (max(60, args.auto_interval), args.auto_limit))
    if args.log_file:
        print('  Logs      : %s' % Path(args.log_file).expanduser())
    print()
    logger.info('Server starting: host=%s port=%s state_home=%s offline=%s read_only=%s',
                args.host, port, fdb.home(), args.offline, args.read_only)
    scheduler = None
    if args.auto_interval > 0 and not args.read_only:
        scheduler = AutoScheduler(ui_service, args.auto_interval, args.auto_limit, args.auto_initial_delay, logger)
        scheduler.start()
        httpd.scheduler = scheduler
        logger.info('Scheduled routine enabled: interval=%ss limit=%s initial_delay=%ss',
                    scheduler.interval, scheduler.limit, scheduler.initial_delay)
    elif args.auto_interval > 0:
        logger.warning('Scheduled routine disabled because the server is read-only')
    if not args.no_browser:
        timer = threading.Timer(0.5, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()

    def stop(signum, frame):
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, stop)
    except (ValueError, OSError):
        pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\nArrêt.')
    finally:
        if scheduler:
            scheduler.stop()
            scheduler.join(timeout=3)
        httpd.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
