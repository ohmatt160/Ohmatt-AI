from sqlalchemy import Column, Integer, String, DateTime, Boolean, ForeignKey, Index, true
from sqlalchemy.orm import relationship
from app.extensions import Base
from app.utils.field_encryption import EncryptedBankToken, attach_bank_token_hash
from datetime import datetime


class BankConnection(Base):
    __tablename__ = "bank_connections"
    __table_args__ = (
        Index("ix_bank_connections_user_active", "user_id", "is_active"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    provider_id = Column(Integer, ForeignKey('bank_providers.id'), nullable=False)

    # Provider-specific data
    access_token = Column(EncryptedBankToken())
    access_token_hash = Column(String(64), index=True)
    token_encrypted = Column(Boolean, nullable=False, default=True, server_default=true())
    item_id = Column(String(200))
    institution_id = Column(String(100))
    institution_name = Column(String(200))

    # Connection metadata
    is_active = Column(Boolean, default=True)
    last_sync = Column(DateTime)
    sync_requested_at = Column(DateTime)
    sync_status = Column(String(32), nullable=False, default="pending", server_default="pending")
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    provider = relationship("BankProvider", back_populates="connections")
    accounts = relationship("BankAccount", back_populates="connection")
    user = relationship("User", back_populates="bank_connections")


attach_bank_token_hash(BankConnection)
