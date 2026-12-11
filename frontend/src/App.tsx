import React from "react";
import { Spin } from "antd";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AuthProvider, useAuth } from "./contexts/AuthContext";
import { CopilotProvider } from "./contexts/CopilotContext";
import { MainLayout } from "./layouts/MainLayout";
import { AICopilotPage } from "./pages/AICopilot";
import { AssetsPage } from "./pages/Assets";
import { AssetBridgePage } from "./pages/AssetBridge";
import { AuditPage } from "./pages/Audit";
import { CredentialsPage } from "./pages/Credentials";
import { DashboardPage } from "./pages/Dashboard";
import { ExecutionsPage } from "./pages/Executions";
import { FileTransferPage } from "./pages/FileTransfer";
import { IntegrationsPage } from "./pages/Integrations";
import { KnowledgePage } from "./pages/Knowledge";
import { LoginPage } from "./pages/Login";
import { CicdPage } from "./pages/Observability/CicdPage";
import { LogsPage } from "./pages/Observability/LogsPage";
import { MonitoringPage } from "./pages/Observability/MonitoringPage";
import { SchedulesPage } from "./pages/Schedules";
import { ScriptsPage } from "./pages/Scripts";
import { TopologyPage } from "./pages/Topology";
import { UsersPage } from "./pages/Users";
import { WorkflowsPage } from "./pages/Workflows";

const ProtectedRoute: React.FC<{ children: React.ReactNode; adminOnly?: boolean }> = ({
  children,
  adminOnly = false,
}) => {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div style={{ height: "100vh", display: "flex", flexDirection: "column", gap: 12, alignItems: "center", justifyContent: "center" }}>
        <Spin size="large" />
        <span style={{ color: "#64748b", fontSize: 13 }}>正在校验安全会话...</span>
      </div>
    );
  }
  if (!user) {
    return <Navigate to="/login" replace />;
  }
  if (adminOnly && user.role !== "admin") {
    return <Navigate to="/dashboard" replace />;
  }
  return <>{children}</>;
};

export const AppRoutes: React.FC = () => {
  return (
    <BrowserRouter>
      <AuthProvider>
        <CopilotProvider>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route
              path="/"
              element={
                <ProtectedRoute>
                  <MainLayout />
                </ProtectedRoute>
              }
            >
              <Route index element={<Navigate to="/dashboard" replace />} />
              <Route path="dashboard" element={<DashboardPage />} />
              <Route path="ai-copilot" element={<AICopilotPage />} />
              <Route path="knowledge" element={<KnowledgePage />} />
              <Route path="assets" element={<AssetsPage />} />
            <Route path="asset-bridge" element={<AssetBridgePage />} />
            <Route path="credentials" element={<CredentialsPage />} />
              <Route path="scripts" element={<ScriptsPage />} />
              <Route path="executions" element={<ExecutionsPage />} />
              <Route path="workflows" element={<WorkflowsPage />} />
              <Route path="file-transfer" element={<FileTransferPage />} />
              <Route path="schedules" element={<SchedulesPage />} />
              <Route path="integrations" element={<IntegrationsPage />} />
              <Route path="observability/monitoring" element={<MonitoringPage />} />
              <Route path="observability/logs" element={<LogsPage />} />
              <Route path="observability/cicd" element={<CicdPage />} />
              <Route path="topology" element={<TopologyPage />} />
              <Route path="audit" element={<AuditPage />} />
            <Route
              path="users"
              element={
                <ProtectedRoute adminOnly>
                  <UsersPage />
                </ProtectedRoute>
              }
            />
          </Route>
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Routes>
        </CopilotProvider>
      </AuthProvider>
    </BrowserRouter>
  );
};
