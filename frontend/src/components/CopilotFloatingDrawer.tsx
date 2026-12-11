import React from "react";
import { FullscreenOutlined, PlusOutlined, RobotOutlined } from "@ant-design/icons";
import { Button, Drawer, FloatButton, Space } from "antd";
import { useLocation, useNavigate } from "react-router-dom";
import { useCopilot } from "../contexts/CopilotContext";
import { CopilotChatPanel } from "./CopilotChatPanel";

export const CopilotFloatingDrawer: React.FC = () => {
  const {
    drawerOpen,
    setDrawerOpen,
    activeSession,
    messages,
    loadingMessages,
    sending,
    openCopilot,
    startNewSession,
    sendMessage,
  } = useCopilot();
  const navigate = useNavigate();
  const location = useLocation();
  const isCopilotPage = location.pathname === "/ai-copilot";

  return (
    <>
      {!isCopilotPage && (
        <FloatButton
          icon={<RobotOutlined />}
          type="primary"
          tooltip="唤起 AI 运维排障副驾驶 (OpsPilot)"
          onClick={openCopilot}
          style={{ right: 24, bottom: 24 }}
        />
      )}

      <Drawer
        title={
          <Space>
            <RobotOutlined style={{ color: "#2563eb" }} />
            <span>AI 运维排障副驾驶 (OpsPilot)</span>
          </Space>
        }
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        width={600}
        styles={{ body: { padding: 16, display: "flex", flexDirection: "column", height: "100%" } }}
        extra={
          <Space size={6}>
            <Button size="small" icon={<PlusOutlined />} onClick={() => void startNewSession()}>
              新会话
            </Button>
            <Button
              size="small"
              icon={<FullscreenOutlined />}
              onClick={() => {
                setDrawerOpen(false);
                navigate("/ai-copilot");
              }}
            >
              全屏工作台
            </Button>
          </Space>
        }
      >
        <CopilotChatPanel
          session={activeSession}
          messages={messages}
          loading={loadingMessages}
          sending={sending}
          onSend={sendMessage}
          onNavigateDone={() => setDrawerOpen(false)}
          compact
        />
      </Drawer>
    </>
  );
};
