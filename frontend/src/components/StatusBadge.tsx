import React from "react";
import { Badge } from "antd";
import type { HostStatus } from "../types/api";

const STATUS_MAP: Record<HostStatus, { status: "success" | "error" | "default"; text: string }> = {
  online: { status: "success", text: "在线" },
  offline: { status: "error", text: "离线" },
  unknown: { status: "default", text: "未探测" },
};

export const StatusBadge: React.FC<{ status: HostStatus }> = ({ status }) => {
  const cfg = STATUS_MAP[status] ?? STATUS_MAP.unknown;
  return <Badge status={cfg.status} text={cfg.text} />;
};
