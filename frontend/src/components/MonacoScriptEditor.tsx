import React, { useEffect, useRef } from "react";
import Editor, { loader, type OnMount } from "@monaco-editor/react";
import * as monaco from "monaco-editor/esm/vs/editor/editor.api";
import "monaco-editor/esm/vs/basic-languages/shell/shell.contribution";
import "monaco-editor/esm/vs/basic-languages/powershell/powershell.contribution";
import "monaco-editor/esm/vs/basic-languages/bat/bat.contribution";
import "monaco-editor/esm/vs/basic-languages/python/python.contribution";
import type { ScriptLanguage, StaticScanFinding } from "../types/api";

// Bundle Monaco locally so intranet/offline deployments make zero external CDN calls
loader.config({ monaco });

const LANGUAGE_MAP: Record<ScriptLanguage, string> = {
  bash: "shell",
  powershell: "powershell",
  bat: "bat",
  python: "python",
};

interface MonacoScriptEditorProps {
  value: string;
  language: ScriptLanguage;
  readOnly?: boolean;
  height?: number | string;
  findings?: StaticScanFinding[];
  onChange?: (val: string) => void;
}

export const MonacoScriptEditor: React.FC<MonacoScriptEditorProps> = ({
  value,
  language,
  readOnly = false,
  height = 440,
  findings = [],
  onChange,
}) => {
  const editorRef = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);

  const applyMarkers = (editor: monaco.editor.IStandaloneCodeEditor, items: StaticScanFinding[]) => {
    const model = editor.getModel();
    if (!model) return;
    const markers: monaco.editor.IMarkerData[] = items.map((item) => ({
      severity:
        item.level === "BLOCK"
          ? monaco.MarkerSeverity.Error
          : monaco.MarkerSeverity.Warning,
      startLineNumber: Math.max(1, Math.min(item.line_no, model.getLineCount())),
      endLineNumber: Math.max(1, Math.min(item.line_no, model.getLineCount())),
      startColumn: 1,
      endColumn: model.getLineMaxColumn(Math.max(1, Math.min(item.line_no, model.getLineCount()))),
      message: `[${item.level} · ${item.rule_id}] ${item.title}：${item.reason}`,
    }));
    monaco.editor.setModelMarkers(model, "command-guard", markers);
  };

  const handleMount: OnMount = (editor) => {
    editorRef.current = editor;
    applyMarkers(editor, findings);
  };

  useEffect(() => {
    if (editorRef.current) {
      applyMarkers(editorRef.current, findings);
    }
  }, [findings, value]);

  return (
    <div
      style={{
        border: "1px solid #1e293b",
        borderRadius: 8,
        overflow: "hidden",
      }}
    >
      <Editor
        height={height}
        language={LANGUAGE_MAP[language] ?? "shell"}
        theme="vs-dark"
        value={value}
        onChange={(v) => onChange?.(v ?? "")}
        onMount={handleMount}
        options={{
          readOnly,
          minimap: { enabled: false },
          fontSize: 13,
          lineHeight: 21,
          scrollBeyondLastLine: false,
          wordWrap: "on",
          automaticLayout: true,
          padding: { top: 12, bottom: 12 },
          renderLineHighlight: "all",
        }}
      />
    </div>
  );
};
