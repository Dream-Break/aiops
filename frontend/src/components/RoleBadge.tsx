import React from "react";
import { Tag } from "antd";
import type { UserRole } from "../types/api";

const ROLE_META: Record<UserRole, { label: string; color: string }> = {
  admin: { label: "管理员", color: "purple" },
  operator: { label: "运维工程师", color: "blue" },
  reviewer: { label: "变更评审员", color: "gold" },
  auditor: { label: "合规审计员", color: "cyan" },
};

export const RoleBadge: React.FC<{ role: UserRole }> = ({ role }) => {
  const meta = ROLE_META[role] ?? { label: role, color: "default" };
  return (
    <Tag color={meta.color} style={{ marginInlineEnd: 0, fontWeight: 500 }}>
      {meta.label}
    </Tag>
  );
};
