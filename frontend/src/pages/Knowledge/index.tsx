import React, { useCallback, useEffect, useState } from "react";
import {
  BookOutlined,
  CheckCircleOutlined,
  DeleteOutlined,
  EyeOutlined,
  FileAddOutlined,
  FileSearchOutlined,
  InboxOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Row,
  Segmented,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  Upload,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import type { UploadFile } from "antd/es/upload";
import dayjs from "dayjs";
import { getErrorMessage } from "../../api/client";
import { knowledgeApi } from "../../api/endpoints";
import { useAuth } from "../../contexts/AuthContext";
import type {
  KnowledgeBase,
  KnowledgeDocStatus,
  KnowledgeDocument,
  KnowledgeSearchResponse,
} from "../../types/api";

const { Text, Paragraph } = Typography;

const DOC_STATUS_META: Record<KnowledgeDocStatus, { label: string; color: string }> = {
  PUBLISHED: { label: "已发布 PUBLISHED", color: "success" },
  PENDING_REVIEW: { label: "待审核复盘", color: "warning" },
  ARCHIVED: { label: "已归档", color: "default" },
};

const SOURCE_TYPE_LABEL: Record<string, string> = {
  manual: "在线撰写",
  upload: "文件上传",
  postmortem_feedback: "故障复盘沉淀",
};

export const KnowledgePage: React.FC = () => {
  const { user, canOperate, isAdmin } = useAuth();
  const canReview = user?.role === "admin" || user?.role === "reviewer";
  const { message } = App.useApp();

  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [selectedKbId, setSelectedKbId] = useState<string | "ALL">("ALL");
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [docs, setDocs] = useState<KnowledgeDocument[]>([]);
  const [loading, setLoading] = useState(false);

  const [kbModalOpen, setKbModalOpen] = useState(false);
  const [kbForm] = Form.useForm();
  const [docModalOpen, setDocModalOpen] = useState(false);
  const [docForm] = Form.useForm();
  const [uploadModalOpen, setUploadModalOpen] = useState(false);
  const [uploadForm] = Form.useForm();
  const [uploadFiles, setUploadFiles] = useState<UploadFile[]>([]);
  const [submitting, setSubmitting] = useState(false);

  const [previewDoc, setPreviewDoc] = useState<KnowledgeDocument | null>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("Nginx 502 upstream timed out 怎么排查");
  const [searching, setSearching] = useState(false);
  const [searchRes, setSearchRes] = useState<KnowledgeSearchResponse | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [kbList, docList] = await Promise.all([
        knowledgeApi.listBases(),
        knowledgeApi.listDocuments({
          kb_id: selectedKbId === "ALL" ? undefined : selectedKbId,
          status: statusFilter === "ALL" ? undefined : statusFilter,
        }),
      ]);
      setBases(kbList);
      setDocs(docList);
    } catch (err) {
      message.error(getErrorMessage(err, "加载企业运维知识库失败"));
    } finally {
      setLoading(false);
    }
  }, [selectedKbId, statusFilter, message]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreateKb = async () => {
    try {
      const vals = await kbForm.validateFields();
      setSubmitting(true);
      await knowledgeApi.createBase({
        name: String(vals.name).trim(),
        description: vals.description,
        category: vals.category || "ops_sop",
      });
      message.success("知识库创建成功");
      setKbModalOpen(false);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "创建知识库失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleCreateDoc = async () => {
    try {
      const vals = await docForm.validateFields();
      setSubmitting(true);
      await knowledgeApi.createDocument(vals.kb_id, {
        title: String(vals.title).trim(),
        content: String(vals.content),
        status: vals.status,
      });
      message.success("知识文档已入库并完成切片");
      setDocModalOpen(false);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "创建知识文档失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleUploadDoc = async () => {
    try {
      const vals = await uploadForm.validateFields();
      const raw = uploadFiles[0]?.originFileObj ?? (uploadFiles[0] as unknown as File | undefined);
      if (!raw) {
        message.warning("请先选择 .md / .txt / .pdf / .docx 文件");
        return;
      }
      setSubmitting(true);
      await knowledgeApi.uploadDocument(vals.kb_id, raw, vals.title?.trim() || undefined, vals.doc_status);
      message.success("文档上传解析与自动切片成功");
      setUploadFiles([]);
      setUploadModalOpen(false);
      await loadAll();
    } catch (err: unknown) {
      if ((err as { errorFields?: unknown })?.errorFields) return;
      message.error(getErrorMessage(err, "上传知识文档失败"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleReviewDoc = async (doc: KnowledgeDocument, decision: "publish" | "archive") => {
    try {
      await knowledgeApi.reviewDocument(doc.id, decision);
      message.success(decision === "publish" ? "已审批发布，AI 检索即可召回" : "已归档下线");
      await loadAll();
    } catch (err) {
      message.error(getErrorMessage(err, "审批失败"));
    }
  };

  const handleSearchTest = async () => {
    if (!searchQuery.trim()) return;
    setSearching(true);
    try {
      const res = await knowledgeApi.search({
        query: searchQuery.trim(),
        kb_ids: selectedKbId === "ALL" ? undefined : [selectedKbId],
        top_k: 5,
      });
      setSearchRes(res);
    } catch (err) {
      message.error(getErrorMessage(err, "RAG 检索测试失败"));
    } finally {
      setSearching(false);
    }
  };

  const columns: ColumnsType<KnowledgeDocument> = [
    {
      title: "知识文档标题",
      key: "title",
      width: 280,
      render: (_, r) => (
        <div>
          <div style={{ fontWeight: 600, color: "#0f172a" }}>{r.title}</div>
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            {r.kb_name || "-"} · {SOURCE_TYPE_LABEL[r.source_type] ?? r.source_type}
          </Text>
        </div>
      ),
    },
    {
      title: "审核状态",
      dataIndex: "status",
      width: 130,
      render: (st: KnowledgeDocStatus) => {
        const meta = DOC_STATUS_META[st] ?? { label: st, color: "default" };
        return <Tag color={meta.color}>{meta.label}</Tag>;
      },
    },
    {
      title: "切片数",
      dataIndex: "chunk_count",
      width: 80,
      render: (c: number) => <Tag color="blue">{c} 片</Tag>,
    },
    {
      title: "更新时间",
      dataIndex: "updated_at",
      width: 145,
      render: (dt: string) => <span className="mono-text">{dayjs(dt).format("MM-DD HH:mm:ss")}</span>,
    },
    {
      title: "操作",
      key: "ops",
      width: 230,
      render: (_, r) => (
        <Space size={2}>
          <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => setPreviewDoc(r)}>
            查看
          </Button>
          {r.status === "PENDING_REVIEW" && canReview && (
            <Button
              type="link"
              size="small"
              icon={<CheckCircleOutlined />}
              onClick={() => void handleReviewDoc(r, "publish")}
            >
              审批发布
            </Button>
          )}
          {canOperate && (
            <Popconfirm
              title={`确认删除知识文档《${r.title}》？`}
              okText="删除"
              cancelText="取消"
              onConfirm={async () => {
                try {
                  await knowledgeApi.deleteDocument(r.id);
                  message.success("文档已删除");
                  await loadAll();
                } catch (err) {
                  message.error(getErrorMessage(err, "删除知识文档失败"));
                }
              }}
            >
              <Button type="link" size="small" danger icon={<DeleteOutlined />}>
                删除
              </Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <Alert
        type="info"
        showIcon
        icon={<SafetyCertificateOutlined />}
        message="企业级知识库 RAG（PostgreSQL pgvector + 纯离线中文关键词双模）：未审核通过 (PENDING_REVIEW) 的故障复盘草稿绝不被 AI 检索召回，审核发布 (PUBLISHED) 后即刻为所有绑定的专项智能体注入内部 SOP 上下文。"
      />

      {/* Knowledge Base Cards */}
      <Row gutter={[14, 14]}>
        {bases.map((kb) => {
          const active = selectedKbId === kb.id;
          return (
            <Col xs={24} md={12} lg={8} key={kb.id}>
              <Card
                className="ops-card"
                size="small"
                style={{
                  cursor: "pointer",
                  borderColor: active ? "#2563eb" : undefined,
                  background: active ? "#eff6ff" : "#ffffff",
                }}
                onClick={() => setSelectedKbId(active ? "ALL" : kb.id)}
                title={
                  <Space size={6}>
                    <BookOutlined style={{ color: "#2563eb" }} />
                    <span>{kb.name}</span>
                    {kb.is_builtin && <Tag color="purple">官方预置</Tag>}
                  </Space>
                }
                extra={
                  !kb.is_builtin &&
                  isAdmin && (
                    <Popconfirm
                      title={`删除知识库 ${kb.name}？`}
                      okText="删除"
                      cancelText="取消"
                      onConfirm={async (e) => {
                        e?.stopPropagation();
                        try {
                          await knowledgeApi.deleteBase(kb.id);
                          message.success("知识库已删除");
                          if (selectedKbId === kb.id) setSelectedKbId("ALL");
                          await loadAll();
                        } catch (err) {
                          message.error(getErrorMessage(err, "删除知识库失败"));
                        }
                      }}
                    >
                      <Button
                        type="text"
                        size="small"
                        danger
                        icon={<DeleteOutlined />}
                        onClick={(e) => e.stopPropagation()}
                      />
                    </Popconfirm>
                  )
                }
              >
                <div style={{ fontSize: 12, color: "#475569", minHeight: 34 }}>
                  {kb.description || "企业运维知识库"}
                </div>
                <Space wrap size={6} style={{ marginTop: 8 }}>
                  <Tag color="green">已发布 {kb.published_doc_count} 篇</Tag>
                  {kb.pending_doc_count > 0 && <Tag color="warning">待审核 {kb.pending_doc_count} 篇</Tag>}
                  <Tag color="blue">{kb.chunk_count} 切片</Tag>
                  <Tag color="cyan">绑定 {kb.bound_agent_count} 智能体</Tag>
                </Space>
              </Card>
            </Col>
          );
        })}
      </Row>

      {/* Document Table & Actions */}
      <Card
        className="ops-card"
        title={
          <Space wrap size={10}>
            <span>知识文档与复盘审核列表（{docs.length}）</span>
            <Segmented
              size="small"
              value={statusFilter}
              onChange={(v) => setStatusFilter(String(v))}
              options={[
                { label: "全部", value: "ALL" },
                { label: "已发布", value: "PUBLISHED" },
                { label: "待审核复盘", value: "PENDING_REVIEW" },
              ]}
            />
          </Space>
        }
        extra={
          <Space wrap size={8}>
            <Button
              icon={<FileSearchOutlined />}
              onClick={() => {
                setSearchOpen(true);
                void handleSearchTest();
              }}
            >
              检索命中测试
            </Button>
            {canOperate && (
              <>
                <Button
                  icon={<PlusOutlined />}
                  onClick={() => {
                    kbForm.resetFields();
                    kbForm.setFieldsValue({ category: "ops_sop" });
                    setKbModalOpen(true);
                  }}
                >
                  新建知识库
                </Button>
                <Button
                  icon={<UploadOutlined />}
                  onClick={() => {
                    uploadForm.resetFields();
                    uploadForm.setFieldsValue({
                      kb_id: selectedKbId === "ALL" ? bases[0]?.id : selectedKbId,
                      doc_status: "PUBLISHED",
                    });
                    setUploadFiles([]);
                    setUploadModalOpen(true);
                  }}
                >
                  上传文档
                </Button>
                <Button
                  type="primary"
                  icon={<FileAddOutlined />}
                  onClick={() => {
                    docForm.resetFields();
                    docForm.setFieldsValue({
                      kb_id: selectedKbId === "ALL" ? bases[0]?.id : selectedKbId,
                      status: "PUBLISHED",
                    });
                    setDocModalOpen(true);
                  }}
                >
                  新建 Markdown
                </Button>
              </>
            )}
            <Button icon={<ReloadOutlined />} onClick={() => void loadAll()} loading={loading} />
          </Space>
        }
      >
        <Table
          rowKey="id"
          columns={columns}
          dataSource={docs}
          loading={loading}
          pagination={{ pageSize: 10 }}
          size="small"
        />
      </Card>

      {/* Create KB Modal */}
      <Modal
        open={kbModalOpen}
        title="新建业务域知识库"
        onCancel={() => setKbModalOpen(false)}
        onOk={() => void handleCreateKb()}
        confirmLoading={submitting}
      >
        <Form form={kbForm} layout="vertical">
          <Form.Item name="name" label="知识库名称" rules={[{ required: true, message: "请输入知识库名称" }]}>
            <Input placeholder="例如：中间件与数据库排障知识库" />
          </Form.Item>
          <Form.Item name="category" label="业务分类">
            <Select
              options={[
                { label: "运维排障 SOP", value: "ops_sop" },
                { label: "中间件与数据库", value: "middleware_db" },
                { label: "变更合规规范", value: "compliance" },
              ]}
            />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={2} placeholder="知识库适用范围说明" />
          </Form.Item>
        </Form>
      </Modal>

      {/* Create Markdown Doc Modal */}
      <Modal
        open={docModalOpen}
        title="在线新建 Markdown 知识文档"
        width={680}
        onCancel={() => setDocModalOpen(false)}
        onOk={() => void handleCreateDoc()}
        confirmLoading={submitting}
      >
        <Form form={docForm} layout="vertical">
          <Form.Item name="kb_id" label="所属知识库" rules={[{ required: true }]}>
            <Select options={bases.map((b) => ({ label: b.name, value: b.id }))} />
          </Form.Item>
          <Form.Item name="title" label="文档标题" rules={[{ required: true, min: 2 }]}>
            <Input placeholder="例如：Redis 连接池打满与大 Key 应急处置 SOP" />
          </Form.Item>
          <Form.Item name="status" label="初始状态">
            <Select
              options={[
                { label: "立即发布 (PUBLISHED，可被 AI 检索)", value: "PUBLISHED" },
                { label: "保存为待审核草稿 (PENDING_REVIEW)", value: "PENDING_REVIEW" },
              ]}
            />
          </Form.Item>
          <Form.Item name="content" label="Markdown 正文（自动按 ~500 字切片）" rules={[{ required: true, min: 10 }]}>
            <Input.TextArea rows={8} className="mono-text" placeholder="# 故障现象&#10;..." />
          </Form.Item>
        </Form>
      </Modal>

      {/* Upload File Modal */}
      <Modal
        open={uploadModalOpen}
        title="上传知识文档（支持 .md / .txt / .pdf / .docx，≤ 10MB）"
        onCancel={() => setUploadModalOpen(false)}
        onOk={() => void handleUploadDoc()}
        confirmLoading={submitting}
      >
        <Form form={uploadForm} layout="vertical">
          <Form.Item name="kb_id" label="所属知识库" rules={[{ required: true }]}>
            <Select options={bases.map((b) => ({ label: b.name, value: b.id }))} />
          </Form.Item>
          <Form.Item name="title" label="文档标题（留空默认取文件名）">
            <Input placeholder="可选覆盖标题" />
          </Form.Item>
          <Form.Item name="doc_status" label="入库状态">
            <Select
              options={[
                { label: "直接发布 (PUBLISHED)", value: "PUBLISHED" },
                { label: "待审核 (PENDING_REVIEW)", value: "PENDING_REVIEW" },
              ]}
            />
          </Form.Item>
          <Form.Item label="选择文档文件" required>
            <Upload.Dragger
              maxCount={1}
              accept=".md,.txt,.pdf,.docx"
              fileList={uploadFiles}
              beforeUpload={(file) => {
                setUploadFiles([
                  {
                    uid: file.uid,
                    name: file.name,
                    size: file.size,
                    type: file.type,
                    status: "done",
                    originFileObj: file,
                  },
                ]);
                return false;
              }}
              onRemove={() => setUploadFiles([])}
            >
              <p className="ant-upload-drag-icon">
                <InboxOutlined />
              </p>
              <p className="ant-upload-text">点击或拖拽上传 Markdown / TXT / PDF / Word 文档</p>
            </Upload.Dragger>
          </Form.Item>
        </Form>
      </Modal>

      {/* Document Preview Drawer */}
      <Drawer
        open={Boolean(previewDoc)}
        onClose={() => setPreviewDoc(null)}
        width={640}
        title={previewDoc?.title || "知识文档详情"}
        extra={
          previewDoc?.status === "PENDING_REVIEW" &&
          canReview && (
            <Button
              type="primary"
              size="small"
              icon={<CheckCircleOutlined />}
              onClick={async () => {
                await handleReviewDoc(previewDoc, "publish");
                setPreviewDoc(null);
              }}
            >
              审批发布生效
            </Button>
          )
        }
      >
        {previewDoc && (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <Space wrap>
              <Tag color={DOC_STATUS_META[previewDoc.status]?.color ?? "default"}>
                {DOC_STATUS_META[previewDoc.status]?.label ?? previewDoc.status}
              </Tag>
              <Tag color="blue">{previewDoc.chunk_count} 个知识切片</Tag>
              <Tag>{SOURCE_TYPE_LABEL[previewDoc.source_type] ?? previewDoc.source_type}</Tag>
            </Space>
            <pre
              className="mono-text"
              style={{
                whiteSpace: "pre-wrap",
                background: "#f8fafc",
                border: "1px solid #e2e8f0",
                borderRadius: 8,
                padding: 14,
                fontSize: 12.5,
                lineHeight: 1.65,
              }}
            >
              {previewDoc.content}
            </pre>
          </div>
        )}
      </Drawer>

      {/* Online Search Hit Tester Drawer */}
      <Drawer
        open={searchOpen}
        onClose={() => setSearchOpen(false)}
        width={620}
        title="在线 RAG 检索命中测试（仅召回已发布 PUBLISHED 知识）"
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <Space.Compact style={{ width: "100%" }}>
            <Input
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="输入运维排障问题测试检索命中..."
              onPressEnter={() => void handleSearchTest()}
            />
            <Button type="primary" loading={searching} onClick={() => void handleSearchTest()}>
              检索测试
            </Button>
          </Space.Compact>

          {searchRes && (
            <Alert
              type="success"
              showIcon
              message={`检索模式：${searchRes.mode === "hybrid_vector" ? "pgvector 混合向量 + 关键词" : "纯离线中文关键词 + 标题加权"} · 命中 ${searchRes.total_hits} 条高相关切片`}
            />
          )}

          {searchRes && searchRes.items.length === 0 ? (
            <Empty description="未匹配到相关已发布知识切片" />
          ) : (
            (searchRes?.items ?? []).map((hit, idx) => (
              <Card
                key={hit.chunk_id}
                size="small"
                title={
                  <Space size={6}>
                    <Tag color="blue">Top {idx + 1}</Tag>
                    <span>{hit.doc_title}</span>
                  </Space>
                }
                extra={<Tag color="purple">相关度 {hit.score}</Tag>}
              >
                <div style={{ fontSize: 11.5, color: "#64748b", marginBottom: 6 }}>
                  所属知识库：{hit.kb_name}
                </div>
                <Paragraph style={{ fontSize: 12.5, marginBottom: 0, whiteSpace: "pre-wrap" }}>
                  {hit.content}
                </Paragraph>
              </Card>
            ))
          )}
        </div>
      </Drawer>
    </div>
  );
};
