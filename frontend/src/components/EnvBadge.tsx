import React from "react";
import { WarningFilled } from "@ant-design/icons";
import { Tag } from "antd";
import type { EnvTag } from "../types/api";

const ENV_STYLE: Record<
  EnvTag,
  { label: string; color: string; bg: string; border: string; strong?: boolean }
> = {
  PRD: {
    label: "PRD 生产",
    color: "#cf1322",
    bg: "#fff1f0",
    border: "#ffa39e",
    strong: true,
  },
  UAT: {
    label: "UAT 预发",
    color: "#d46b08",
    bg: "#fff7e6",
    border: "#ffd591",
  },
  TEST: {
    label: "TEST 测试",
    color: "#0958d9",
    bg: "#e6f4ff",
    border: "#91caff",
  },
  DEV: {
    label: "DEV 开发",
    color: "#389e0d",
    bg: "#f6ffed",
    border: "#b7eb8f",
  },
};

export const EnvBadge: React.FC<{ env: EnvTag; compact?: boolean }> = ({ env, compact = false }) => {
  const cfg = ENV_STYLE[env] ?? ENV_STYLE.DEV;
  return (
    <Tag
      icon={cfg.strong ? <WarningFilled /> : undefined}
      style={{
        color: cfg.color,
        backgroundColor: cfg.bg,
        borderColor: cfg.border,
        fontWeight: cfg.strong ? 700 : 600,
        marginInlineEnd: 0,
      }}
    >
      {compact ? env : cfg.label}
    </Tag>
  );
};
