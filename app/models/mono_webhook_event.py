from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, JSON, String

from app.extensions import Base


class MonoWebhookEvent(Base):
    __tablename__ = "mono_webhook_events"
    __table_args__ = (
        Index("ix_mono_webhook_events_dispatch", "status", "available_at"),
        Index("ix_mono_webhook_events_account", "account_id", "created_at"),
    )

    id = Column(Integer, primary_key=True)
    event_id = Column(String(200), nullable=False, unique=True)
    event_type = Column(String(100), nullable=False)
    account_id = Column(String(100), nullable=False)
    connection_id = Column(Integer)
    app_id = Column(String(100))
    data_status = Column(String(32))
    sync_status = Column(String(40))
    has_new_data = Column(Boolean)
    retrieved_data = Column(JSON)
    status = Column(String(20), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    available_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    locked_at = Column(DateTime)
    processed_at = Column(DateTime)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_error_code = Column(String(100))
