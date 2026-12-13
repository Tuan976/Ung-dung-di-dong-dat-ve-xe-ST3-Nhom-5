import os
from flask_mail import Mail
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO
from itsdangerous import URLSafeTimedSerializer
from payos import PayOS
from sqlalchemy import event
from sqlalchemy.engine import Engine


db = SQLAlchemy()
mail = Mail()
_socketio_mq = os.getenv('SOCKETIO_MESSAGE_QUEUE') or os.getenv('REDIS_URL') or None
socketio = SocketIO(
    cors_allowed_origins="*",
    async_mode='threading',
    message_queue=_socketio_mq,
    ping_timeout=20,
    ping_interval=10,
)
payos_client = None
serializer = None


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    """Enable WAL mode and busy_timeout on SQLite to support concurrent WebRTC signaling writes."""
    try:
        module_name = type(dbapi_connection).__module__
        if 'sqlite' in module_name:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()
    except Exception:
        pass


def init_extensions(app):
    global payos_client, serializer
    db.init_app(app)
    mail.init_app(app)
    socketio.init_app(app)
    serializer = URLSafeTimedSerializer(app.config['SECRET_KEY'])

    client_id = app.config.get('PAYOS_CLIENT_ID')
    api_key = app.config.get('PAYOS_API_KEY')
    checksum_key = app.config.get('PAYOS_CHECKSUM_KEY')

    if client_id and api_key and checksum_key:
        payos_client = PayOS(
            client_id=client_id,
            api_key=api_key,
            checksum_key=checksum_key,
        )
    else:
        payos_client = None
