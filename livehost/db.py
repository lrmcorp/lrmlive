"""Skema database (SQLite untuk dev, PostgreSQL untuk produksi)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------- Basis pengetahuan


class Product(Base):
    __tablename__ = "product"
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    aliases: Mapped[list] = mapped_column(JSON, default=list)  # nama panggilan dari admin
    claims: Mapped[list] = mapped_column(JSON, default=list)  # klaim manfaat yang BOLEH diucapkan
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    clip_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source: Mapped[str] = mapped_column(String(30), default="shopee")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    variants: Mapped[list["Variant"]] = relationship(back_populates="product", cascade="all, delete-orphan")


class Variant(Base):
    __tablename__ = "variant"
    model_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("product.item_id"))
    name: Mapped[str] = mapped_column(String(300), default="")
    price: Mapped[float] = mapped_column(Float)
    original_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stock: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    product: Mapped[Product] = relationship(back_populates="variants")


class Promo(Base):
    __tablename__ = "promo"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # voucher | discount
    name: Mapped[str] = mapped_column(String(300))
    code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    detail: Mapped[str] = mapped_column(Text)  # teks fakta siap ucap, mis. "potongan Rp10.000 min. belanja Rp100.000"
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Policy(Base):
    __tablename__ = "policy"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)  # retur, ongkir, cod, garansi, ...
    text: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- Live


class AvatarBinding(Base):
    """Aturan 4: satu avatar hanya untuk satu akun toko (unik dua arah)."""

    __tablename__ = "avatar_binding"
    avatar_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    shop_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LiveSession(Base):
    __tablename__ = "live_session"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shopee_session_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    shop_id: Mapped[int] = mapped_column(BigInteger)
    host_type: Mapped[str] = mapped_column(String(10), default="ai")  # ai | human
    is_test: Mapped[bool] = mapped_column(Boolean, default=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Metrik manual untuk sesi live manusia (kalau tidak ada dari API).
    manual_metrics: Mapped[dict] = mapped_column(JSON, default=dict)


class Comment(Base):
    __tablename__ = "comment"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("live_session.id"))
    dedupe_key: Mapped[str] = mapped_column(String(120))
    user_id: Mapped[str] = mapped_column(String(64))
    username: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(20), default="other")
    # new | queued | answered | escalated | ignored | manual | skipped | duplicate
    status: Mapped[str] = mapped_column(String(20), default="new")
    reply_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)  # komentar masuk -> mulai diucapkan
    ready_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)  # komentar masuk -> jawaban siap
    __table_args__ = (UniqueConstraint("session_id", "dedupe_key"),)


class Utterance(Base):
    """Log SEMUA ucapan AI (brief komponen 5)."""

    __tablename__ = "utterance"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("live_session.id"))
    # script | reply | greet | cta | voucher | manual | escalate | system
    kind: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text)
    fact_ids: Mapped[list] = mapped_column(JSON, default=list)
    item_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    comment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    spoken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Order(Base):
    __tablename__ = "order_rec"
    order_sn: Mapped[str] = mapped_column(String(64), primary_key=True)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_amount: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(40), default="")


class SessionMetric(Base):
    __tablename__ = "session_metric"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("live_session.id"))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


def make_engine(url: str):
    kwargs = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    Base.metadata.create_all(engine)
    return engine


def make_sessionmaker(url: str):
    return sessionmaker(bind=make_engine(url), expire_on_commit=False)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite mengembalikan datetime tanpa zona; anggap UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
