import React from "react";
import { RocketOutlined } from "@ant-design/icons";
import { Button, Card, Result, Space, Tag } from "antd";
import { useNavigate } from "react-router-dom";

interface ComingSoonProps {
  title: string;
  sprint: string;
  description: string;
  highlights: string[];
}

export const ComingSoonPage: React.FC<ComingSoonProps> = ({
  title,
  sprint,
  description,
  highlights,
}) => {
  const navigate = useNavigate();

  return (
    <Card className="ops-card">
      <Result
        icon={<RocketOutlined style={{ color: "#2563eb" }} />}
        title={
          <Space>
            <span>{title}</span>
            <Tag color="geekblue">{sprint} 规划模块</Tag>
          </Space>
        }
        subTitle={description}
        extra={
          <Space>
            <Button type="primary" onClick={() => navigate("/assets")}>
              前往主机资产管理
            </Button>
            <Button onClick={() => navigate("/dashboard")}>返回总览大屏</Button>
          </Space>
        }
      >
        <div
          style={{
            maxWidth: 640,
            margin: "0 auto",
            background: "#f8fafc",
            border: "1px solid #e2e8f0",
            borderRadius: 10,
            padding: 18,
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: 10, color: "#0f172a" }}>
            该阶段核心交付清单（按 M1 工程规范分期实施）：
          </div>
          <ul style={{ margin: 0, paddingLeft: 20, color: "#475569", lineHeight: 2 }}>
            {highlights.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      </Result>
    </Card>
  );
};
