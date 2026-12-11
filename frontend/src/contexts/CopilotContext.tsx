import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { agentsApi, copilotApi } from "../api/endpoints";
import type {
  AIAgent,
  AIChatMessage,
  AIChatSession,
  ChatContextType,
  CopilotActionCard,
  KBCitationItem,
  LiveToolStep,
} from "../types/api";

interface CopilotLaunchRequest {
  contextType: ChatContextType;
  contextId?: string | null;
  title?: string;
  autoPrompt?: string;
  agentId?: string | null;
}

interface CopilotContextValue {
  drawerOpen: boolean;
  setDrawerOpen: (open: boolean) => void;
  agents: AIAgent[];
  activeAgent: AIAgent | null;
  setActiveAgent: (agent: AIAgent | null) => void;
  refreshAgents: () => Promise<AIAgent[]>;
  activeSession: AIChatSession | null;
  messages: AIChatMessage[];
  sending: boolean;
  loadingMessages: boolean;
  liveSteps: LiveToolStep[];
  streamingText: string;
  streamingCards: CopilotActionCard[];
  streamingCitations: KBCitationItem[];
  openCopilot: () => void;
  openCopilotWithContext: (req: CopilotLaunchRequest) => Promise<void>;
  selectSession: (session: AIChatSession) => Promise<void>;
  startNewSession: (title?: string, agentId?: string | null) => Promise<AIChatSession>;
  sendMessage: (content: string) => Promise<void>;
}

const CopilotContext = createContext<CopilotContextValue | null>(null);

export const CopilotProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [agents, setAgents] = useState<AIAgent[]>([]);
  const [activeAgent, setActiveAgent] = useState<AIAgent | null>(null);
  const [activeSession, setActiveSession] = useState<AIChatSession | null>(null);
  const [messages, setMessages] = useState<AIChatMessage[]>([]);
  const [sending, setSending] = useState(false);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [liveSteps, setLiveSteps] = useState<LiveToolStep[]>([]);
  const [streamingText, setStreamingText] = useState("");
  const [streamingCards, setStreamingCards] = useState<CopilotActionCard[]>([]);
  const [streamingCitations, setStreamingCitations] = useState<KBCitationItem[]>([]);

  const refreshAgents = useCallback(async () => {
    try {
      const list = await agentsApi.list();
      setAgents(list);
      setActiveAgent((prev) => {
        if (prev) {
          const fresh = list.find((a) => a.id === prev.id && a.enabled);
          if (fresh) return fresh;
        }
        return list.find((a) => a.slug === "incident-rca-expert" && a.enabled) ?? list[0] ?? null;
      });
      return list;
    } catch {
      return [];
    }
  }, []);

  useEffect(() => {
    const tok = localStorage.getItem("aiops_access_token");
    if (tok) {
      void refreshAgents();
    }
  }, [refreshAgents]);

  const selectSession = useCallback(
    async (session: AIChatSession) => {
      setActiveSession(session);
      if (session.agent_id && agents.length > 0) {
        const matched = agents.find((a) => a.id === session.agent_id);
        if (matched) setActiveAgent(matched);
      }
      setLoadingMessages(true);
      try {
        setMessages(await copilotApi.listMessages(session.id));
      } finally {
        setLoadingMessages(false);
      }
    },
    [agents],
  );

  const startNewSession = useCallback(
    async (title?: string, agentId?: string | null) => {
      const targetAgentId = agentId ?? activeAgent?.id ?? null;
      const sess = await copilotApi.createSession({
        title,
        context_type: "general",
        agent_id: targetAgentId,
      });
      setActiveSession(sess);
      setMessages([]);
      return sess;
    },
    [activeAgent],
  );

  const _runStreamingTurn = useCallback(async (sess: AIChatSession, text: string) => {
    const tempUserId = `temp-user-${Date.now()}`;
    const optimisticUser: AIChatMessage = {
      id: tempUserId,
      session_id: sess.id,
      role: "user",
      content: text,
      tool_calls: [],
      action_cards: [],
      kb_citations: [],
      mode: "user",
      model_name: "user",
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUser]);
    setSending(true);
    setLiveSteps([]);
    setStreamingText("");
    setStreamingCards([]);
    setStreamingCitations([]);

    const stepHistory: Array<{
      tool_id: string;
      arguments: Record<string, unknown>;
      ok: boolean;
      duration_ms: number;
      summary: string;
    }> = [];
    let accText = "";
    let accCards: CopilotActionCard[] = [];
    let accCitations: KBCitationItem[] = [];

    try {
      await copilotApi.streamMessage(sess.id, text, {
        onToolStart: (ev) => {
          setLiveSteps((prev) => [
            ...prev.filter((s) => s.step !== ev.step),
            { step: ev.step, tool_id: ev.tool_id, label: ev.label },
          ]);
        },
        onToolDone: (ev) => {
          setLiveSteps((prev) =>
            prev.map((s) =>
              s.step === ev.step
                ? { ...s, ok: ev.ok, duration_ms: ev.duration_ms, summary: ev.summary }
                : s,
            ),
          );
          stepHistory.push({
            tool_id: ev.tool_id,
            arguments: {},
            ok: ev.ok,
            duration_ms: ev.duration_ms,
            summary: ev.summary,
          });
        },
        onToken: (ev) => {
          accText += ev.delta;
          setStreamingText(accText);
        },
        onCitations: (ev) => {
          accCitations = ev.kb_citations || [];
          setStreamingCitations(accCitations);
        },
        onCards: (ev) => {
          accCards = ev.action_cards || [];
          setStreamingCards(accCards);
        },
        onDone: (ev) => {
          const finalAssistant: AIChatMessage = {
            id: ev.assistant_message_id,
            session_id: sess.id,
            role: "assistant",
            content: accText,
            tool_calls: stepHistory,
            action_cards: accCards,
            kb_citations: accCitations,
            mode: ev.mode,
            model_name: ev.model_name,
            created_at: ev.created_at || new Date().toISOString(),
          };
          setMessages((prev) => [
            ...prev.map((m) => (m.id === tempUserId ? { ...m, id: ev.user_message_id } : m)),
            finalAssistant,
          ]);
        },
      });
    } finally {
      setSending(false);
      setLiveSteps([]);
      setStreamingText("");
      setStreamingCards([]);
      setStreamingCitations([]);
    }
  }, []);

  const sendMessage = useCallback(
    async (content: string) => {
      const text = content.trim();
      if (!text) return;
      let target = activeSession;
      if (!target || (activeAgent && target.agent_id && target.agent_id !== activeAgent.id)) {
        target = await copilotApi.createSession({
          context_type: "general",
          agent_id: activeAgent?.id ?? null,
        });
        setActiveSession(target);
        setMessages([]);
      }
      await _runStreamingTurn(target, text);
    },
    [activeSession, activeAgent, _runStreamingTurn],
  );

  const openCopilotWithContext = useCallback(
    async (req: CopilotLaunchRequest) => {
      setDrawerOpen(true);
      setLoadingMessages(true);
      try {
        const sess = await copilotApi.createSession({
          title: req.title,
          context_type: req.contextType,
          context_id: req.contextId ?? null,
          agent_id: req.agentId ?? activeAgent?.id ?? null,
        });
        setActiveSession(sess);
        setMessages([]);
        setLoadingMessages(false);

        if (req.autoPrompt?.trim()) {
          await _runStreamingTurn(sess, req.autoPrompt.trim());
        }
      } finally {
        setLoadingMessages(false);
      }
    },
    [_runStreamingTurn, activeAgent],
  );

  const openCopilot = useCallback(() => {
    if (agents.length === 0) void refreshAgents();
    setDrawerOpen(true);
  }, [agents.length, refreshAgents]);

  return (
    <CopilotContext.Provider
      value={{
        drawerOpen,
        setDrawerOpen,
        agents,
        activeAgent,
        setActiveAgent,
        refreshAgents,
        activeSession,
        messages,
        sending,
        loadingMessages,
        liveSteps,
        streamingText,
        streamingCards,
        streamingCitations,
        openCopilot,
        openCopilotWithContext,
        selectSession,
        startNewSession,
        sendMessage,
      }}
    >
      {children}
    </CopilotContext.Provider>
  );
};

export const useCopilot = (): CopilotContextValue => {
  const ctx = useContext(CopilotContext);
  if (!ctx) throw new Error("useCopilot must be used inside CopilotProvider");
  return ctx;
};
