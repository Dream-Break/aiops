import React from "react";
import { Tag } from "antd";
import type { ScriptStatus } from "../types/api";

const STATUS_META: Record<ScriptStatus, { label: string; color: string }> = {
  DRAFT: { label: "草稿 DRAFT", color: "default" },
  REVIEWING: { label: "待评审 REVIEWING", color: "processing" },
  REVIEW_APPROVED: { label: "评审通过 APPROVED", color: "cyan" },
  NON_PROD_VERIFIED: { label: "非生产实测 VERIFIED", color: "geekblue" },
  PUBLISHED: { label: "已定稿 PUBLISHED", color: "success" },
  DEPRECATED: { label: "已废弃 DEPRECATED", color: "error" },
};

export const ScriptStatusBadge: React.FC<{ status: ScriptStatus }> = ({ status }) => {
  const meta = STATUS_META[status] ?? STATUS_META.DRAFT;
  return (
    <Tag color={meta.color} style={{ marginInlineEnd: 0, fontWeight: 600 }}>
      {meta.label}
    </Tag>
  );
};

export const RISK_COLORS: Record<string, string> = {
  LOW: "success",
  MEDIUM: "warning",
  HIGH: "volcano",
  CRITICAL: "error",
};
