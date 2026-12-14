import React, { useEffect, useRef, useState } from "react";
import { CloseOutlined, SafetyCertificateOutlined, WarningFilled } from "@ant-design/icons";
import { Alert, App, Button, Drawer, Modal, Space, Tag } from "antd";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { getErrorMessage } from "../api/client";
import { terminalApi } from "../api/endpoints";
import type { Host } from "../types/api";
import { EnvBadge } from "./EnvBadge";

interface WebSSHTerminalDrawerProps {
  host: Host | null;
  open: boolean;
  onClose: () => void;
}

export const WebSSHTerminalDrawer: React.FC<WebSSHTerminalDrawerProps> = ({
  host,
  open,
  onClose,
}) => {
  const { message, notification } = App.useApp();
  const [prdConfirmOpen, setPrdConfirmOpen] = useState(false);
  const [prdConfirmed, setPrdConfirmed] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [statusLabel, setStatusLabel] = useState<"idle" | "connecting" | "connected" | "closed">("idle");
  const [sessionId, setSessionId] = useState<string | null>(null);

  const termContainerRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const resizeHandlerRef = useRef<(() => void) | null>(null);

  const cleanupConnection = () => {
    if (resizeHandlerRef.current) {
      window.removeEventListener("resize", resizeHandlerRef.current);
      resizeHandlerRef.current = null;
    }
    if (wsRef.current) {
      try {
        wsRef.current.onopen = null;
        wsRef.current.onmessage = null;
        wsRef.current.onclose = null;
        wsRef.current.onerror = null;
        wsRef.current.close();
      } catch {
        // ignore
      }
      wsRef.current = null;
    }
    if (termRef.current) {
      try {
        termRef.current.dispose();
      } catch {
        // ignore
      }
      termRef.current = null;
    }
    fitRef.current = null;
    setStatusLabel("idle");
    setSessionId(null);
  };

  useEffect(() => {
    if (!open || !host) {
      cleanupConnection();
      setPrdConfirmOpen(false);
      setPrdConfirmed(false);
      return;
    }
    if (host.env_tag === "PRD" && !prdConfirmed) {
      setPrdConfirmOpen(true);
      return;
    }

    let cancelled = false;
    let fitTimer: number | null = null;
    const startSession = async () => {
      setConnecting(true);
      setStatusLabel("connecting");
      try {
        const ticketRes = await terminalApi.createTicket(host.id, host.env_tag === "PRD");
        if (cancelled) return;

        // Wait a tick for drawer body DOM mount
        await new Promise((r) => setTimeout(r, 80));
        const el = termContainerRef.current;
        if (!el || cancelled) return;

        const term = new Terminal({
          cursorBlink: true,
          fontSize: 13.5,
          lineHeight: 1.35,
          fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace',
          theme: {
            background: "#090d16",
            foreground: "#e2e8f0",
            cursor: "#38bdf8",
            selectionBackground: "rgba(56, 189, 248, 0.28)",
          },
        });
        const fitAddon = new FitAddon();
        term.loadAddon(fitAddon);
        term.open(el);
        fitAddon.fit();
        term.writeln(
          `\x1b[1;36m[AI Ops WebSSH]\x1b[0m 正在连接 ${host.hostname} (${host.ip}:${host.port}) [${host.env_tag}] ...`,
        );

        termRef.current = term;
        fitRef.current = fitAddon;

        const wsProto = window.location.protocol === "https:" ? "wss" : "ws";
        const cols = term.cols || 120;
        const rows = term.rows || 34;
        const wsUrl = `${wsProto}://${window.location.host}/ws/v1/terminal/${host.id}?ticket=${encodeURIComponent(ticketRes.ticket)}&cols=${cols}&rows=${rows}`;
        const ws = new WebSocket(wsUrl);
        wsRef.current = ws;

        ws.onopen = () => {
          if (cancelled) return;
          setStatusLabel("connected");
          term.focus();
        };

        ws.onmessage = (ev) => {
          try {
            const msg = JSON.parse(String(ev.data)) as {
              type: string;
              data?: string;
              session_id?: string;
              message?: string;
              rule_ids?: string[];
              command?: string;
            };
            if (msg.type === "ready") {
              setSessionId(msg.session_id ?? null);
            } else if (msg.type === "output" && msg.data) {
              term.write(msg.data);
            } else if (msg.type === "security_alert") {
              notification.error({
                message: "WebSSH 高危命令安全拦截",
                description: `已阻断指令 [${msg.command ?? ""}]（规则：${(msg.rule_ids ?? []).join(", ")}）并上报安全审计`,
              });
            } else if (msg.type === "error" && msg.message) {
              term.writeln(`\r\n\x1b[1;31m[错误] ${msg.message}\x1b[0m`);
            }
          } catch {
            // ignore malformed frame
          }
        };

        ws.onclose = () => {
          setStatusLabel("closed");
          term.writeln("\r\n\x1b[33m[AI Ops WebSSH] 会话已关闭，命令记录已归档审计。\x1b[0m");
        };

        term.onData((data) => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "input", data }));
          }
        });

        const handleResize = () => {
          if (!fitRef.current || !termRef.current) return;
          fitRef.current.fit();
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(
              JSON.stringify({
                type: "resize",
                cols: termRef.current.cols,
                rows: termRef.current.rows,
              }),
            );
          }
        };
        resizeHandlerRef.current = handleResize;
        window.addEventListener("resize", handleResize);
        fitTimer = window.setTimeout(handleResize, 320);
      } catch (err) {
        message.error(getErrorMessage(err, "申请 WebSSH 终端会话失败"));
        setStatusLabel("closed");
      } finally {
        setConnecting(false);
      }
    };

    void startSession();
    return () => {
      cancelled = true;
      if (fitTimer !== null) {
        window.clearTimeout(fitTimer);
        fitTimer = null;
      }
      cleanupConnection();
    };
  }, [open, host?.id, prdConfirmed]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <Modal
        open={prdConfirmOpen}
        title={
          <Space style={{ color: "#cf1322" }}>
            <WarningFilled />
            <span>生产环境 (PRD) WebSSH 高危接入确认</span>
          </Space>
        }
        okText="我已知悉风险，确认打开 PRD 终端"
        okButtonProps={{ danger: true }}
        cancelText="取消"
        onCancel={() => {
          setPrdConfirmOpen(false);
          onClose();
        }}
        onOk={() => {
          setPrdConfirmOpen(false);
          setPrdConfirmed(true);
        }}
      >
        <Alert
          type="error"
          showIcon
          message={`即将接入生产主机：${host?.hostname ?? ""} (${host?.ip ?? ""})`}
          description="本次终端打开请求、全部输入命令行及高危拦截将实时写入合规审计中心，危险破坏性指令将被物理熔断阻止执行。"
        />
      </Modal>

      <Drawer
        open={open && !prdConfirmOpen}
        onClose={onClose}
        keyboard={false}
        width="76%"
        title={
          <Space size={10}>
            <span>在线 WebSSH 终端</span>
            {host && <EnvBadge env={host.env_tag} />}
            <Tag className="mono-text">{host ? `${host.hostname} (${host.ip}:${host.port})` : ""}</Tag>
            {statusLabel === "connected" && <Tag color="success">PTY 已连接</Tag>}
            {statusLabel === "connecting" && <Tag color="processing">正在握手...</Tag>}
            {statusLabel === "closed" && <Tag color="default">已断开</Tag>}
            {sessionId && (
              <Tag color="geekblue" className="mono-text">
                会话 {sessionId.slice(0, 8)}
              </Tag>
            )}
          </Space>
        }
        extra={
          <Button icon={<CloseOutlined />} onClick={onClose}>
            关闭终端
          </Button>
        }
        styles={{ body: { padding: 14, display: "flex", flexDirection: "column", gap: 10, background: "#0f172a" } }}
      >
        {host?.env_tag === "PRD" ? (
          <Alert
            type="error"
            showIcon
            icon={<WarningFilled />}
            message="⚠️ PRD 生产环境受控终端 · 全程操作已审计留痕（命中 BLOCK 级高危指令将强制阻断回车下发）"
          />
        ) : (
          <Alert
            type="info"
            showIcon
            icon={<SafetyCertificateOutlined />}
            message="受控 WebSSH 终端：单次 60 秒 Ticket 鉴权 · 实时命令审计与高危命令防误操作拦截已启用"
          />
        )}

        <div
          ref={termContainerRef}
          onClick={() => termRef.current?.focus()}
          style={{
            flex: 1,
            minHeight: 480,
            background: "#090d16",
            borderRadius: 8,
            padding: 8,
            border: host?.env_tag === "PRD" ? "1px solid #ef4444" : "1px solid #1e293b",
            opacity: connecting ? 0.8 : 1,
          }}
        />
      </Drawer>
    </>
  );
};
