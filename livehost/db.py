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
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Product(Base):
    __tablename__ = "product"
    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    aliases: Mapped[list] = mapped_column(JSON, default=list)  # nama panggilan dari admin
    claims: Mapped[list] = mapped_column(JSON, default=list)  # klaim manfaat yang boleh diucapkan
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


class AvatarBinding(Base):
    """Aturan 4: satu avatar hanya untuk satu akun toko (unik dua arah)."""

    __tablename__ = "avatar_binding"
    avatar_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    shop_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AppSetting(Base):
    """Pilihan yang diubah dari dashboard dan harus bertahan setelah restart, mis. karakter host."""

    __tablename__ = "app_setting"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(String(200))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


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
    # new | queued | answered | escalated | ignored | manual | skipped | duplicate | seen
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
    # script | reply | greet | react | cta | voucher | manual | escalate | system
    kind: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text)
    fact_ids: Mapped[list] = mapped_column(JSON, default=list)
    item_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    comment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    spoken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MarketShop(Base):
    """Toko marketplace yang terhubung (Shopee atau TikTok Shop), satu baris per toko.

    Token akses disimpan terenkripsi (Fernet) di kolom token_enc; kunci enkripsi ada di secret server, tidak di repo
    dan tidak di database (aturan 7). Di TikTok satu login penjual bisa membawa beberapa toko: toko-toko itu berbagi
    token dan seller_id yang sama.
    """

    __tablename__ = "market_shop"
    __table_args__ = (UniqueConstraint("platform", "shop_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))  # shopee | tiktok
    shop_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200), default="")
    region: Mapped[str | None] = mapped_column(String(8), nullable=True)
    seller_id: Mapped[str | None] = mapped_column(String(128), nullable=True)  # TikTok open_id
    cipher: Mapped[str | None] = mapped_column(String(200), nullable=True)  # TikTok shop_cipher
    token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    access_expire_at: Mapped[float | None] = mapped_column(Float, nullable=True)  # epoch detik
    status: Mapped[str] = mapped_column(String(24), default="terhubung")  # terhubung | perlu_login | diputus
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    connected_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Pesanan yang dibuat sejak waktu ini sudah lengkap di database; sebelum itu belum pernah diambil.
    history_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Order(Base):
    """Pesanan Shopee dan TikTok Shop. Data pembeli disimpan seminimal mungkin: nama pembeli (username Shopee atau nama penerima TikTok), tanpa alamat atau
    telepon.

    Kunci order_sn: no. pesanan Shopee apa adanya (data lama tetap cocok), dan "tiktok:<id>" untuk TikTok Shop.
    No. pesanan yang ditampilkan ada di order_id.
    """

    __tablename__ = "order_rec"
    order_sn: Mapped[str] = mapped_column(String(64), primary_key=True)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_amount: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(40), default="")
    # Kolom di bawah ditambahkan belakangan; semuanya nullable supaya bisa ditambah ke tabel lama (lihat make_engine).
    update_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pay_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ship_by_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    cod: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    buyer_username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    shipping_carrier: Mapped[str | None] = mapped_column(String(120), nullable=True)
    package_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tracking_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    items: Mapped[list | None] = mapped_column(JSON, nullable=True)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)  # kosong = shopee (data lama)
    shop_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_status: Mapped[str | None] = mapped_column(String(40), nullable=True)  # status asli platform
    # Halaman Pesanan & resi: kapan pengiriman diatur dan resi dicetak dari dashboard ini.
    arranged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    printed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    printed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Rincian dana dari platform: {"net": dana bersih, "fees": {nama: jumlah}, "refund": jumlah}. Lihat market/extras.py.
    income: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    income_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SkuPack(Base):
    """Isi per karton untuk satu kode barang (SKU), dipakai rekap pesanan per barang."""

    __tablename__ = "sku_pack"
    sku: Mapped[str] = mapped_column(String(120), primary_key=True)
    pcs_per_carton: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SkuCost(Base):
    """HPP (harga pokok) satu kode barang, diisi pemilik. Dipakai halaman Laba."""

    __tablename__ = "sku_cost"
    sku: Mapped[str] = mapped_column(String(320), primary_key=True)
    cost: Mapped[float] = mapped_column(Float)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BizCost(Base):
    """Biaya usaha di luar marketplace (gaji, sewa, kemasan). Biaya bulanan dibagi rata per hari."""

    __tablename__ = "biz_cost"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    amount: Mapped[float] = mapped_column(Float)
    kind: Mapped[str] = mapped_column(String(10))  # sekali | harian | bulanan
    start_day: Mapped[str] = mapped_column(String(10))  # TTTT-BB-HH, WIB
    end_day: Mapped[str | None] = mapped_column(String(10), nullable=True)  # kosong = masih berjalan
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdSpend(Base):
    """Iklan Shopee per toko per hari, dari API iklan. Belum termasuk PPN."""

    __tablename__ = "ad_spend"
    __table_args__ = (UniqueConstraint("platform", "shop_id", "day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))
    shop_id: Mapped[str] = mapped_column(String(64))
    day: Mapped[str] = mapped_column(String(10))
    expense: Mapped[float] = mapped_column(Float, default=0)
    gmv: Mapped[float] = mapped_column(Float, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    impressions: Mapped[int] = mapped_column(BigInteger, default=0)
    orders: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ReturnRec(Base):
    """Permintaan retur Shopee. Foto dan data pembeli tidak disimpan."""

    __tablename__ = "return_rec"
    return_sn: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), default="shopee")
    shop_id: Mapped[str] = mapped_column(String(64))
    order_id: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(40), default="")
    reason: Mapped[str] = mapped_column(String(200), default="")
    refund_amount: Mapped[float] = mapped_column(Float, default=0)
    items: Mapped[list | None] = mapped_column(JSON, nullable=True)
    tracking_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    create_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class StockItem(Base):
    """Stok per varian di tiap toko Shopee, salinan terakhir dari Shopee."""

    __tablename__ = "stock_item"
    __table_args__ = (UniqueConstraint("platform", "shop_id", "item_id", "model_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))
    shop_id: Mapped[str] = mapped_column(String(64), index=True)
    item_id: Mapped[int] = mapped_column(BigInteger)
    model_id: Mapped[int] = mapped_column(BigInteger, default=0)
    name: Mapped[str] = mapped_column(String(300), default="")
    variant: Mapped[str] = mapped_column(String(300), default="")
    sku: Mapped[str] = mapped_column(String(320), default="")
    stock: Mapped[int] = mapped_column(Integer, default=0)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PushEvent(Base):
    """Notifikasi dari Shopee (push) atau TikTok Shop (webhook) yang lolos cek tanda tangan."""

    __tablename__ = "push_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[int] = mapped_column(Integer)
    shop_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)  # kosong = shopee
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class SessionMetric(Base):
    __tablename__ = "session_metric"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("live_session.id"))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class AdminUser(Base):
    """Akun dashboard. Peran "pemilik" mengelola akun dan menghubungkan toko; "admin" menjaga live;
    "packing" hanya melihat pesanan."""
    __tablename__ = "admin_user"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(16), default="admin")
    password_hash: Mapped[str] = mapped_column(String(200))
    # Naik setiap password diganti atau direset, supaya login lama akun itu tidak berlaku lagi.
    pw_version: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditLog(Base):
    """Siapa melakukan apa dari dashboard: ambil alih suara, blokir, stop, dan perubahan akun."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    username: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(Text, default="")


def make_engine(url: str):
    kwargs = {"pool_pre_ping": True}  # Postgres di-restart: koneksi mati diganti, bukan jadi error 500
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    Base.metadata.create_all(engine)
    add_missing_columns(engine)
    return engine


def add_missing_columns(engine) -> None:
    """create_all tidak menambah kolom ke tabel yang sudah ada. Kolom nullable yang belum ada ditambahkan di sini,
    supaya database yang sudah jalan di server tidak perlu dibuat ulang."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have or not col.nullable:
                    continue
                ddl = col.type.compile(engine.dialect)
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}'))


class HostShop(Base):
    """Aturan 4: satu host hanya untuk satu akun toko. Satu toko boleh punya banyak host, supaya tiap live bisa berganti."""

    __tablename__ = "host_shop"
    host_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    shop_id: Mapped[int] = mapped_column(BigInteger, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DemoStep(Base):
    """Satu langkah demo produk: foto atau video asli produk dan penjelasannya. Penjelasan ini FAKTA dari pemilik."""

    __tablename__ = "demo_step"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(BigInteger, index=True)
    text: Mapped[str] = mapped_column(String(300))
    media: Mapped[str] = mapped_column(String(80))  # nama berkas di data/demo
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def make_sessionmaker(url: str):
    return sessionmaker(bind=make_engine(url), expire_on_commit=False)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite mengembalikan datetime tanpa zona; anggap UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
