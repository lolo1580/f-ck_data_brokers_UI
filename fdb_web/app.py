"""Flask application factory."""
import logging

from flask import Flask, send_from_directory

import fdb_ui_service as service
from .api import bp as api_bp
from .config import WebConfig
from .logging import setup_logging
from .scheduler import RoutineScheduler
from .security import install_security


def create_app(config=None, start_scheduler=False):
    cfg = config or WebConfig()
    app = Flask(
        __name__,
        static_folder=str(cfg.ui_root / 'static'),
        static_url_path='/static',
    )
    app.json.ensure_ascii = False
    app.config.update(
        FDB_CONFIG=cfg,
        FDB_TOKEN=cfg.token,
        MAX_CONTENT_LENGTH=1024 * 1024,
        JSON_AS_ASCII=False,
    )
    app.extensions['fdb_config'] = cfg
    app.extensions['fdb_service'] = service.UiService(offline=cfg.offline, read_only=cfg.read_only)

    logger = setup_logging(cfg.log_file)
    app.extensions['fdb_logger'] = logger
    app.logger.handlers = logger.handlers
    app.logger.setLevel(logging.INFO)
    app.logger.propagate = False

    install_security(app)
    app.register_blueprint(api_bp)

    @app.get('/')
    def index():
        return send_from_directory(str(cfg.ui_root), 'index.html')

    @app.get('/favicon.ico')
    def favicon():
        return send_from_directory(str(cfg.ui_root / 'static'), 'favicon.svg', mimetype='image/svg+xml')

    scheduler = None
    if cfg.scheduler_enabled:
        scheduler = RoutineScheduler(
            app.extensions['fdb_service'], cfg.auto_interval, cfg.auto_limit,
            cfg.auto_initial_delay, logger, timezone=cfg.timezone,
        )
        app.extensions['fdb_scheduler'] = scheduler
        if start_scheduler:
            scheduler.start()
    else:
        app.extensions['fdb_scheduler'] = None

    return app
