"""
Relational schema for the shared-expenses app.

Design notes (see DECISIONS.md for the full reasoning):
- Group membership is time-boxed (joined_at / left_at) instead of a simple
  many-to-many, because the whole point of this assignment is that
  membership changes over time and balance math must respect that.
- Expenses store BOTH the original currency/amount and the converted INR
  amount, so nothing is silently overwritten (Priya's requirement).
- ExpenseSplit is a separate table (one row per participant per expense) so
  that "why do I owe X" can always be answered by joining back to it
  (Rohan's requirement) instead of only storing a final number.
- Settlements are a distinct table from Expenses. A payment between two
  people is never allowed to live in the expenses table.
- ImportBatch / ImportAnomaly give a full audit trail of the CSV import:
  every problem detected, what policy was applied, and whether it is still
  waiting on human approval (Meera's requirement).
"""
from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Float, Boolean, DateTime, ForeignKey, Text, UniqueConstraint
)
from sqlalchemy.orm import relationship, declarative_base

Base = declarative_base()


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True, nullable=False)  # normalized, lowercase
    display_name = Column(String, nullable=False)
    password_hash = Column(String, nullable=True)  # null for guest / import-only users
    is_guest = Column(Boolean, default=False)  # e.g. Kabir - never logs in, exists only to be split against
    created_at = Column(DateTime, default=datetime.utcnow)


class Group(Base):
    __tablename__ = "groups"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(Integer, ForeignKey("users.id"))


class GroupMembership(Base):
    """
    Time-boxed membership. left_at = NULL means still an active member.
    A user can have more than one row per group if they leave and rejoin.
    """
    __tablename__ = "group_memberships"
    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, ForeignKey("groups.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    joined_at = Column(DateTime, nullable=False)
    left_at = Column(DateTime, nullable=True)

    group = relationship("Group")
    user = relationship("User")


class Expense(Base):
    __tablename__ = "expenses"
    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, ForeignKey("groups.id"), nullable=False)
    description = Column(String, nullable=False)
    expense_date = Column(DateTime, nullable=False)

    paid_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)  # nullable: "unknown payer" anomaly
    original_amount = Column(Float, nullable=False)
    original_currency = Column(String, nullable=False, default="INR")
    fx_rate_to_inr = Column(Float, nullable=False, default=1.0)
    amount_inr = Column(Float, nullable=False)  # original_amount * fx_rate_to_inr, rounded to paise

    split_type = Column(String, nullable=False)  # equal | unequal | percentage | share
    notes = Column(Text, nullable=True)

    # Lifecycle / review status. Nothing gets silently deleted or auto-trusted.
    # active               -> counts toward balances
    # pending_review       -> imported but held back until a human resolves an anomaly
    # duplicate_rejected   -> confirmed duplicate, excluded from balances, kept for audit trail
    # void                 -> zero-value / cancelled, kept for audit trail, no balance impact
    status = Column(String, nullable=False, default="active")

    source = Column(String, nullable=False, default="manual")  # manual | import
    import_row_id = Column(Integer, ForeignKey("import_anomalies.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    splits = relationship("ExpenseSplit", back_populates="expense", cascade="all, delete-orphan")


class ExpenseSplit(Base):
    """One row per person participating in an expense. This is what lets us
    answer Rohan's 'show me exactly which expenses make up the 2,300' request:
    we always join expenses -> expense_splits -> users, never store a bare number."""
    __tablename__ = "expense_splits"
    id = Column(Integer, primary_key=True)
    expense_id = Column(Integer, ForeignKey("expenses.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    raw_input_value = Column(Float, nullable=True)  # the % or share-count or unequal amount as given
    share_amount_inr = Column(Float, nullable=False)  # final computed INR amount owed by this person

    expense = relationship("Expense", back_populates="splits")
    user = relationship("User")


class Settlement(Base):
    """A direct payment between two people that reduces balances. Distinct
    from Expense on purpose (see DECISIONS.md - 'settlement vs expense')."""
    __tablename__ = "settlements"
    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, ForeignKey("groups.id"), nullable=False)
    paid_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    paid_to_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    amount_inr = Column(Float, nullable=False)
    settled_at = Column(DateTime, nullable=False)
    notes = Column(Text, nullable=True)
    source = Column(String, nullable=False, default="manual")  # manual | import
    created_at = Column(DateTime, default=datetime.utcnow)


class ImportBatch(Base):
    __tablename__ = "import_batches"
    id = Column(Integer, primary_key=True)
    group_id = Column(Integer, ForeignKey("groups.id"), nullable=False)
    filename = Column(String, nullable=False)
    imported_at = Column(DateTime, default=datetime.utcnow)
    imported_by = Column(Integer, ForeignKey("users.id"))
    total_rows = Column(Integer, default=0)
    anomaly_count = Column(Integer, default=0)


class ImportAnomaly(Base):
    """One row per data problem detected during import. This table IS the
    import report (Deliverable #6) and the raw material for SCOPE.md."""
    __tablename__ = "import_anomalies"
    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("import_batches.id"), nullable=False)
    row_number = Column(Integer, nullable=False)  # 1-indexed, matches CSV row (header = row 0)
    raw_row_json = Column(Text, nullable=False)
    anomaly_types = Column(Text, nullable=False)  # comma-separated tags, e.g. "duplicate,percentage_mismatch"
    description = Column(Text, nullable=False)  # human-readable explanation
    policy_applied = Column(Text, nullable=False)  # what the importer did about it
    resolution_status = Column(String, nullable=False, default="auto_resolved")
    # auto_resolved        -> importer applied a documented, reversible policy, no action needed
    # pending_approval     -> importer held the row back (e.g. duplicate candidate), needs a human decision
    # approved / rejected  -> a human has since acted on a pending_approval row
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    linked_expense_id = Column(Integer, ForeignKey("expenses.id"), nullable=True)
