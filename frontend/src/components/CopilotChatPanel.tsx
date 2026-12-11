import React, { useEffect, useRef, useState } from "react";
import {
  ApartmentOutlined,
  BookOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  CodeOutlined,
  PlayCircleOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SendOutlined,
  ToolOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Card, Collapse, Empty, Input, Modal, Space, Spin, Tag, Typography } from "antd";
import dayjs from "dayjs";
import { useNavigate } from "react-router-dom";
import { getErrorMessage } from "../api/client";
import { knowledgeApi } from "../api/endpoints";
import { EnvBadge } from "./EnvBadge";
import { useAuth } from "../contexts/AuthContext";
import { useCopilot } from "../contexts/CopilotContext";
import type { AIChatMessage, AIChatSession, CopilotActionCard } from "../types/api";

const { Text } = Typography;

interface CopilotChatPanelProps {
  session: AIChatSession | null;
  messages: AIChatMessage[];
  loading: boolean;
  sending: boolean;
  onSend: (content: string) => Promise<void>;
  onNavigateDone?: () => void;
  compact?: boolean;
}

const QUICK_PROMPTS = [
  "排查当前活跃告警与支付网关主机健康状况",
  "检索最近 ERROR 日志模式并关联 GitLab 发布流水线",
  "推荐当前可用的已定稿自动化编排与处置脚本",
];

function renderInlineMarkdown(text: string): React.ReactNode[] {
  const parts: React.ReactNode[] = [];
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    const tok = match[0];
    if (tok.startsWith("**") && tok.endsWith("**")) {
      parts.push(<strong key={key++}>{tok.slice(2, -2)}</strong>);
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      parts.push(
        <code
          key={key++}
          className="mono-text"
          style={{
            background: "#f1f5f9",
            color: "#0f172a",
            padding: "1px 5px",
            borderRadius: 4,
            fontSize: "0.9em",
          }}
        >
          {tok.slice(1, -1)}
        </code>,
      );
    }
    lastIndex = match.index + tok.length;
  }
  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }
  return parts;
}

const SafeMarkdownContent: React.FC<{ content: string }> = ({ content }) => {
  const lines = content.split(/\r?\n/);
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      {lines.map((raw, idx) => {
        const line = raw.trimEnd();
        if (!line.trim()) {
          return <div key={idx} style={{ height: 4 }} />;
        }
        if (line.startsWith("### ")) {
          return (
            <div key={idx} style={{ fontWeight: 700, fontSize: 14.5, color: "#0f172a", marginTop: 2 }}>
              {renderInlineMarkdown(line.slice(4))}
            </div>
          );
        }
        if (line.startsWith("#### ")) {
          return (
            <div key={idx} style={{ fontWeight: 700, fontSize: 13.5, color: "#1e3a8a", marginTop: 6 }}>
              {renderInlineMarkdown(line.slice(5))}
            </div>
          );
        }
        if (line.startsWith("- ")) {
          return (
            <div key={idx} style={{ paddingLeft: 12, display: "flex", gap: 6 }}>
              <span style={{ color: "#2563eb", fontWeight: 700 }}>•</span>
              <span style={{ flex: 1 }}>{renderInlineMarkdown(line.slice(2))}</span>
            </div>
          );
        }
        return <div key={idx}>{renderInlineMarkdown(line)}</div>;
      })}
    </div>
  );
};

export const CopilotChatPanel: React.FC<CopilotChatPanelProps> = ({
  session,
  messages,
  loading,
  sending,
  onSend,
  onNavigateDone,
  compact = false,
}) => {
  const [draft, setDraft] = useState("");
  const [postmortemMsg, setPostmortemMsg] = useState<AIChatMessage | null>(null);
  const [postmortemTitle, setPostmortemTitle] = useState("");
  const [savingPostmortem, setSavingPostmortem] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const navigate = useNavigate();
  const { message } = App.useApp();
  const { canOperate } = useAuth();
  const { activeAgent, liveSteps, streamingText, streamingCards, streamingCitations } = useCopilot();

  const quickPrompts =
    activeAgent?.quick_prompts && activeAgent.quick_prompts.length > 0
      ? activeAgent.quick_prompts
      : QUICK_PROMPTS;

  const handleConfirmPostmortem = async () => {
    if (!postmortemMsg) return;
    setSavingPostmortem(true);
    try {
      await knowledgeApi.submitPostmortem({
        title: postmortemTitle.trim() || "故障复盘沉淀",
        content: postmortemMsg.content,
        source_ref_id: session?.id,
      });
      message.success("已沉淀至知识库待审核列表 (PENDING_REVIEW)，审核发布后即刻被 AI 检索");
      setPostmortemMsg(null);
    } catch (err) {
      message.error(getErrorMessage(err, "沉淀复盘知识失败"));
    } finally {
      setSavingPostmortem(false);
    }
  };

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages, sending, liveSteps, streamingText, streamingCards]);

  const handleSend = async (text?: string) => {
    const val = (text ?? draft).trim();
    if (!val || sending) return;
    if (!text) setDraft("");
    await onSend(val);
  };

  const handleCardAction = (card: CopilotActionCard) => {
    const hostIdsParam =
      card.target_host_ids && card.target_host_ids.length > 0
        ? card.target_host_ids.join(",")
        : "";
    if (card.card_type === "RUN_PUBLISHED_WORKFLOW" && card.workflow_id) {
      const qs = new URLSearchParams({ workflowId: card.workflow_id, autoOpen: "1" });
      if (hostIdsParam) qs.set("hostIds", hostIdsParam);
      navigate(`/workflows?${qs.toString()}`);
      onNavigateDone?.();
      return;
    }
    if (card.card_type === "RUN_PUBLISHED_SCRIPT" && card.asset_id) {
      const qs = new URLSearchParams({ launchAssetId: card.asset_id });
      if (card.version_id) qs.set("versionId", card.version_id);
      if (hostIdsParam) qs.set("hostIds", hostIdsParam);
      navigate(`/executions?${qs.toString()}`);
      onNavigateDone?.();
      return;
    }
    if (card.card_type === "CREATE_SCRIPT_DRAFT" && card.draft_payload) {
      const qs = new URLSearchParams({
        aiDraftReq: card.draft_payload.requirement,
        lang: card.draft_payload.language || "bash",
        mode: card.draft_payload.access_mode || "write_change",
      });
      const targetHost = card.draft_payload.host_id || card.target_host_ids?.[0];
      if (targetHost) qs.set("hostId", targetHost);
      navigate(`/scripts?${qs.toString()}`);
      onNavigateDone?.();
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", gap: 10 }}>
      <Alert
        type="info"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="受控只读隔离已开启：AI 助手仅能调用只读查询与已定稿只读诊断工具；任何变更必须通过下方安全行动卡片由人工确认并走变更门禁。"
        style={{ padding: "8px 12px" }}
      />

      {session?.context_snapshot && Object.keys(session.context_snapshot).length > 0 && (
        <div
          style={{
            padding: "6px 10px",
            borderRadius: 8,
            background: "#f8fafc",
            border: "1px solid #e2e8f0",
            fontSize: 12,
            display: "flex",
            flexWrap: "wrap",
            gap: 8,
            alignItems: "center",
          }}
        >
          <Tag color="purple" style={{ marginInlineEnd: 0 }}>
            关联上下文：{session.context_type}
          </Tag>
          {Boolean(session.context_snapshot.env_tag) && (
            <EnvBadge env={session.context_snapshot.env_tag as "DEV" | "TEST" | "UAT" | "PRD"} compact />
          )}
          <Text ellipsis style={{ maxWidth: compact ? 290 : 560, fontSize: 12 }}>
            {String(
              session.context_snapshot.title ||
                session.context_snapshot.hostname ||
                session.context_snapshot.execution_id ||
                session.context_id ||
                "",
            )}
          </Text>
        </div>
      )}

      {/* Messages area */}
      <div
        ref={scrollRef}
        style={{
          flex: 1,
          minHeight: compact ? 320 : 420,
          overflowY: "auto",
          padding: "8px 4px",
          display: "flex",
          flexDirection: "column",
          gap: 12,
        }}
      >
        {loading ? (
          <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 8, paddingTop: 48 }}>
            <Spin />
            <Text type="secondary" style={{ fontSize: 12 }}>
              正在加载排障对话...
            </Text>
          </div>
        ) : messages.length === 0 ? (
          <div style={{ padding: "24px 8px", textAlign: "center" }}>
            <Empty
              description={
                activeAgent
                  ? `当前专家「${activeAgent.name}」已就绪，选择场景快捷提问或直接输入`
                  : "输入运维排障问题，或点击下方快捷指令跨系统只读定位"
              }
            />
            <Space wrap style={{ marginTop: 12, justifyContent: "center" }}>
              {quickPrompts.map((q) => (
                <Button key={q} size="small" onClick={() => void handleSend(q)}>
                  {q}
                </Button>
              ))}
            </Space>
          </div>
        ) : (
          messages.map((msg) => {
            const isUser = msg.role === "user";
            return (
              <div
                key={msg.id}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  alignItems: isUser ? "flex-end" : "flex-start",
                  gap: 6,
                }}
              >
                <Space size={6} style={{ fontSize: 11.5, color: "#64748b" }}>
                  {isUser ? <UserOutlined /> : <RobotOutlined style={{ color: "#2563eb" }} />}
                  <span>{isUser ? "我" : "AI 运维副驾驶 (OpsPilot)"}</span>
                  {!isUser && (
                    <Tag color={msg.mode === "llm" ? "purple" : "geekblue"} style={{ fontSize: 10.5, marginInlineEnd: 0 }}>
                      {msg.mode === "llm" ? `LLM: ${msg.model_name}` : "离线真工具推理"}
                    </Tag>
                  )}
                  <span>{dayjs(msg.created_at).format("HH:mm:ss")}</span>
                </Space>

                {!isUser && msg.tool_calls && msg.tool_calls.length > 0 && (
                  <div style={{ width: "100%" }}>
                    <Collapse
                      size="small"
                      items={[
                        {
                          key: "traces",
                          label: (
                            <Space size={6}>
                              <ToolOutlined style={{ color: "#0284c7" }} />
                              <span style={{ fontSize: 12 }}>
                                只读工具调用溯源（已执行 {msg.tool_calls.length} 步）
                              </span>
                            </Space>
                          ),
                          children: (
                            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                              {msg.tool_calls.map((tc, idx) => (
                                <div
                                  key={`${tc.tool_id}-${idx}`}
                                  style={{
                                    display: "flex",
                                    justifyContent: "space-between",
                                    alignItems: "center",
                                    gap: 8,
                                    padding: "5px 8px",
                                    background: "#f8fafc",
                                    borderRadius: 6,
                                    border: "1px solid #e2e8f0",
                                    fontSize: 11.5,
                                  }}
                                >
                                  <Space size={6} wrap>
                                    {tc.ok ? (
                                      <CheckCircleOutlined style={{ color: "#16a34a" }} />
                                    ) : (
                                      <CloseCircleOutlined style={{ color: "#dc2626" }} />
                                    )}
                                    <Tag color="cyan" className="mono-text" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                                      {tc.tool_id}
                                    </Tag>
                                    <span>{tc.summary}</span>
                                  </Space>
                                  <span className="mono-text" style={{ color: "#64748b", flexShrink: 0 }}>
                                    {tc.duration_ms}ms
                                  </span>
                                </div>
                              ))}
                            </div>
                          ),
                        },
                      ]}
                    />
                  </div>
                )}

                <div
                  style={{
                    maxWidth: isUser ? "84%" : "100%",
                    width: isUser ? "auto" : "100%",
                    padding: "10px 14px",
                    borderRadius: 10,
                    background: isUser ? "#2563eb" : "#ffffff",
                    color: isUser ? "#ffffff" : "#0f172a",
                    border: isUser ? "none" : "1px solid #e2e8f0",
                    wordBreak: "break-word",
                    fontSize: 13,
                    lineHeight: 1.65,
                  }}
                >
                  {isUser ? msg.content : <SafeMarkdownContent content={msg.content} />}
                </div>

                {!isUser && msg.kb_citations && msg.kb_citations.length > 0 && (
                  <div style={{ width: "100%" }}>
                    <Collapse
                      size="small"
                      items={[
                        {
                          key: "kb",
                          label: (
                            <Space size={6}>
                              <BookOutlined style={{ color: "#7c3aed" }} />
                              <span style={{ fontSize: 12 }}>
                                📚 参考企业知识库（{msg.kb_citations.length} 篇已发布 SOP）
                              </span>
                            </Space>
                          ),
                          children: (
                            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                              {msg.kb_citations.map((c, idx) => (
                                <div
                                  key={`${c.doc_id}-${idx}`}
                                  style={{
                                    padding: "6px 10px",
                                    background: "#f5f3ff",
                                    borderRadius: 6,
                                    border: "1px solid #ddd6fe",
                                    fontSize: 12,
                                  }}
                                >
                                  <div style={{ display: "flex", justifyContent: "space-between", fontWeight: 600 }}>
                                    <span>《{c.doc_title}》</span>
                                    <Tag color="purple" style={{ marginInlineEnd: 0, fontSize: 10.5 }}>
                                      相关度 {c.score}
                                    </Tag>
                                  </div>
                                  <div style={{ fontSize: 11.5, color: "#475569", marginTop: 3 }}>
                                    {c.excerpt}
                                  </div>
                                </div>
                              ))}
                            </div>
                          ),
                        },
                      ]}
                    />
                  </div>
                )}

                {!isUser && canOperate && (
                  <div style={{ display: "flex", justifyContent: "flex-end", width: "100%" }}>
                    <Button
                      size="small"
                      type="link"
                      icon={<BookOutlined />}
                      onClick={() => {
                        setPostmortemMsg(msg);
                        setPostmortemTitle(
                          `复盘沉淀：${session?.title?.replace(/^诊断：/, "") || "生产故障排障经验"}`,
                        );
                      }}
                    >
                      沉淀为故障复盘知识
                    </Button>
                  </div>
                )}

                {!isUser && msg.action_cards && msg.action_cards.length > 0 && (
                  <div style={{ width: "100%", display: "flex", flexDirection: "column", gap: 8 }}>
                    {msg.action_cards.map((card, idx) => {
                      const isTrackA = card.card_type !== "CREATE_SCRIPT_DRAFT";
                      return (
                        <Card
                          key={`${card.card_type}-${idx}`}
                          size="small"
                          style={{
                            borderColor: isTrackA ? "#93c5fd" : "#fcd34d",
                            background: isTrackA ? "#eff6ff" : "#fffbeb",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 10 }}>
                            <div style={{ flex: 1 }}>
                              <Space size={6} wrap>
                                <Tag color={isTrackA ? "blue" : "gold"} style={{ marginInlineEnd: 0 }}>
                                  {isTrackA ? "轨道 A · 已定稿受控执行" : "轨道 B · 生成草稿进治理流"}
                                </Tag>
                                {card.requires_change_gate && (
                                  <Tag color="red" style={{ marginInlineEnd: 0 }}>
                                    PRD 需 ITSM 变更单门禁
                                  </Tag>
                                )}
                              </Space>
                              <div style={{ fontWeight: 600, marginTop: 6, color: "#0f172a" }}>{card.title}</div>
                              <div style={{ fontSize: 12, color: "#475569", marginTop: 2 }}>{card.reason}</div>
                            </div>
                            <Button
                              type="primary"
                              size="small"
                              icon={
                                card.card_type === "RUN_PUBLISHED_WORKFLOW" ? (
                                  <ApartmentOutlined />
                                ) : card.card_type === "RUN_PUBLISHED_SCRIPT" ? (
                                  <PlayCircleOutlined />
                                ) : (
                                  <CodeOutlined />
                                )
                              }
                              onClick={() => handleCardAction(card)}
                            >
                              {card.card_type === "CREATE_SCRIPT_DRAFT" ? "去生成草稿" : "去确认执行"}
                            </Button>
                          </div>
                        </Card>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })
        )}
        {sending && (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <Space size={6} style={{ fontSize: 11.5, color: "#64748b" }}>
              <RobotOutlined style={{ color: "#2563eb" }} />
              <span>AI 运维副驾驶 (OpsPilot)</span>
              <Tag color="processing" style={{ fontSize: 10.5, marginInlineEnd: 0 }}>
                SSE 流式推理中
              </Tag>
            </Space>

            {liveSteps.length > 0 && (
              <div
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: 6,
                  padding: 10,
                  borderRadius: 8,
                  background: "#f8fafc",
                  border: "1px solid #e2e8f0",
                }}
              >
                {liveSteps.map((st) => (
                  <div
                    key={st.step}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      gap: 8,
                      fontSize: 12,
                    }}
                  >
                    <Space size={6}>
                      {st.ok === undefined ? (
                        <Spin size="small" />
                      ) : st.ok ? (
                        <CheckCircleOutlined style={{ color: "#16a34a" }} />
                      ) : (
                        <CloseCircleOutlined style={{ color: "#dc2626" }} />
                      )}
                      <Tag color="cyan" className="mono-text" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                        {st.tool_id}
                      </Tag>
                      <span>{st.ok === undefined ? st.label : st.summary}</span>
                    </Space>
                    {st.duration_ms !== undefined && (
                      <span className="mono-text" style={{ color: "#64748b" }}>
                        {st.duration_ms}ms
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}

            {streamingText ? (
              <div
                style={{
                  padding: "10px 14px",
                  borderRadius: 10,
                  background: "#ffffff",
                  color: "#0f172a",
                  border: "1px solid #bfdbfe",
                  wordBreak: "break-word",
                  fontSize: 13,
                  lineHeight: 1.65,
                }}
              >
                <SafeMarkdownContent content={streamingText} />
              </div>
            ) : (
              liveSteps.length === 0 && (
                <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "6px 10px" }}>
                  <Spin size="small" />
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    正在调度只读工具链建立诊断上下文...
                  </Text>
                </div>
              )
            )}

            {streamingCitations.length > 0 && (
              <Alert
                type="info"
                showIcon
                icon={<BookOutlined />}
                message={`📚 已引用企业知识库 ${streamingCitations.length} 篇内部 SOP：${streamingCitations.map((c) => `《${c.doc_title}》`).join("、")}`}
              />
            )}

            {streamingCards.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {streamingCards.map((card, idx) => (
                  <Card key={`stream-card-${idx}`} size="small" style={{ borderColor: "#93c5fd", background: "#eff6ff" }}>
                    <div style={{ fontWeight: 600 }}>{card.title}</div>
                    <div style={{ fontSize: 12, color: "#475569" }}>{card.reason}</div>
                  </Card>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Input box */}
      <div style={{ display: "flex", gap: 8, paddingTop: 6, borderTop: "1px solid #e5e7eb" }}>
        <Input.TextArea
          rows={2}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="输入排障问题（Shift+Enter 换行，Enter 发送）..."
          onPressEnter={(e) => {
            if (!e.shiftKey) {
              e.preventDefault();
              void handleSend();
            }
          }}
        />
        <Button
          type="primary"
          icon={<SendOutlined />}
          loading={sending}
          disabled={!draft.trim()}
          onClick={() => void handleSend()}
          style={{ height: "auto" }}
        >
          发送
        </Button>
      </div>

      <Modal
        open={Boolean(postmortemMsg)}
        title="沉淀为企业运维故障复盘知识（待审核草稿）"
        onCancel={() => setPostmortemMsg(null)}
        onOk={() => void handleConfirmPostmortem()}
        confirmLoading={savingPostmortem}
        okText="提交待审核"
      >
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message="审核隔离保护：提交后将生成 PENDING_REVIEW 草稿，需由管理员/评审员在「运维知识库 RAG」审批发布后方可被 AI 检索召回。"
        />
        <Input
          value={postmortemTitle}
          onChange={(e) => setPostmortemTitle(e.target.value)}
          placeholder="请输入复盘知识标题"
        />
      </Modal>
    </div>
  );
};
