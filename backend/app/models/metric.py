import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Index, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class HostMetricSample(Base):
    """Time-series host resource sample collected by lightweight read-only SSH sampler."""

    __tablename__ = "host_metric_samples"
    __table_args__ = (Index("ix_host_metric_samples_host_sampled", "host_id", "sampled_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    host_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("hosts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cpu_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    mem_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    disk_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    load_1m: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    net_rx_kb: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_tx_kb: Mapped[float | None] = mapped_column(Float, nullable=True)
    sampled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True
    )
