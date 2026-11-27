from sqlalchemy import Column, Integer, String, ForeignKey, UniqueConstraint

from app.extensions import Base


class MerchantCategoryRule(Base):
    __tablename__ = "merchant_category_rules"
    __table_args__ = (UniqueConstraint("user_id", "merchant_key", name="uq_merchant_category_rule_user_key"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    merchant_key = Column(String(200), nullable=False)
    merchant_name = Column(String(200), nullable=False)
    category = Column(String(100), nullable=False)
