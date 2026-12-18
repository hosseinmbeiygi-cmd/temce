"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import AppLayout from "@/components/layout/AppLayout";
import Skeleton from "@/components/Skeleton";
import { Card } from "@/components/ui/Card";
import { apiGet } from "@/lib/api";
import {
  CheckCircle2,
  XCircle,
  AlertTriangle,
  Database,
  Clock,
  HelpCircle,
  HardDrive,
} from "lucide-react";

interface HealthMetric {
  label: string;
  status: "healthy" | "warning" | "error" | "unknown";
  value: string;
  details: string;
  icon: string;
  lastUpdated: string;
}

interface DataSourceStatus {
  source: string;
  type: string;
  status: "connected" | "disconnected" | "degraded";
  latency: string;
  lastSync: string;
  recordsCount: number;
  errorRate: string;
}

interface DataQualityIssue {
  id: string;
  severity: "critical" | "major" | "minor";
  source: string;
  description: string;
  affectedRecords: number;
  detectedAt: string;
}

interface DataHealthResponse {
  timestamp: string;
  metrics: HealthMetric[];
  sources: DataSourceStatus[];
  issues: DataQualityIssue[];
}

function fmtTimestamp(value: string): string {
  if (!value || value === "—") return "—";
  try {
    return new Date(value).toLocaleString("fa-IR", { hour: "2-digit", minute: "2-digit" });
  } catch {
    return value;
  }
}

function getStatusIcon(status: string) {
  if (status === "healthy" || status === "connected") return CheckCircle2;
  if (status === "warning" || status === "degraded") return AlertTriangle;
  if (status === "error" || status === "disconnected") return XCircle;
  return HelpCircle;
}

function getStatusColor(status: string): string {
  if (status === "healthy" || status === "connected") return "text-accent-emerald";
  if (status === "warning" || status === "degraded") return "text-accent-amber";
  if (status === "error" || status === "disconnected") return "text-accent-rose";
  return "text-surface-500";
}

function getStatusBg(status: string): string {
  if (status === "healthy" || status === "connected") return "bg-accent-emerald/10";
  if (status === "warning" || status === "degraded") return "bg-accent-amber/10";
  if (status === "error" || status === "disconnected") return "bg-accent-rose/10";
  return "bg-surface-800/30";
}

function getSeverityColor(severity: string): string {
  if (severity === "critical") return "text-accent-rose bg-accent-rose/10";
  if (severity === "major") return "text-accent-amber bg-accent-amber/10";
  return "text-accent-cyan bg-accent-cyan/10";
}

type TabKey = "overview" | "sources" | "issues";

export default function DataHealthPage() {
  const [activeTab, setActiveTab] = useState<TabKey>("overview");

  const { data: healthData, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["data-health"],
    queryFn: () =>
      apiGet<{ success: boolean; data: DataHealthResponse }>("/system/health").then((r) => r.data!),
    staleTime: 30000,
    refetchInterval: 60_000,
  });

  const metrics = healthData?.metrics ?? [];
  const sources = healthData?.sources ?? [];
  const issues = healthData?.issues ?? [];

  const TABS: { key: TabKey; label: string }[] = [
    { key: "overview", label: "نمای کلی" },
    { key: "sources", label: "منابع داده" },
    { key: "issues", label: "مشکلات" },
  ];

  return (
    <AppLayout title="سلامت داده" subtitle="وضعیت سرویس‌ها، منابع داده و کیفیت اطلاعات">
      {/* Tabs */}
      <div className="mb-6 flex gap-1 rounded-lg bg-surface-800/50 p-1 w-fit">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setActiveTab(t.key)}
            className={`rounded-md px-4 py-2 text-xs font-medium transition-colors ${
              activeTab === t.key ? "bg-surface-700 text-surface-100 shadow-sm" : "text-surface-500 hover:text-surface-300"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {isError && (
        <div className="mb-4 flex items-center gap-2 rounded-lg border border-accent-rose/30 bg-accent-rose/10 p-3 text-xs text-accent-rose">
          <XCircle className="size-4 flex-shrink-0" />
          <span className="flex-1">دریافت داده سلامت ناموفق بود: {String(error)}</span>
          <button onClick={() => refetch()} className="rounded px-2 py-1 hover:bg-accent-rose/20">
            تلاش دوباره
          </button>
        </div>
      )}

      {isLoading ? (
        <div className="space-y-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-24 w-full" />
          ))}
        </div>
      ) : activeTab === "overview" ? (
        /* Overview - Health Metrics */
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {metrics.map((m, i) => {
            const Icon = getStatusIcon(m.status);
            return (
              <div key={i} className="glass-card p-4">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-xs text-surface-500">{m.label}</span>
                  <Icon className={`size-4 ${getStatusColor(m.status)}`} />
                </div>
                <div dir="ltr" className={`text-lg font-bold mb-1 ${getStatusColor(m.status)}`}>{m.value}</div>
                <p className="text-[10px] text-surface-500">{m.details}</p>
                <div className="mt-2 flex items-center gap-1 text-[9px] text-surface-600">
                  <Clock className="size-3" />
                  {fmtTimestamp(m.lastUpdated)}
                </div>
              </div>
            );
          })}
        </div>
      ) : activeTab === "sources" ? (
        /* Data Sources */
        <Card title="منابع داده" subtitle="وضعیت اتصال و آخرین همگام‌سازی">
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-surface-800 text-surface-500">
                  <th className="text-right py-3 px-2 font-medium">منبع</th>
                  <th className="text-right py-3 px-2 font-medium">نوع</th>
                  <th className="text-center py-3 px-2 font-medium">وضعیت</th>
                  <th className="text-center py-3 px-2 font-medium">تأخیر</th>
                  <th className="text-center py-3 px-2 font-medium">آخرین همگام</th>
                  <th className="text-center py-3 px-2 font-medium">تعداد رکورد</th>
                  <th className="text-center py-3 px-2 font-medium">خطا</th>
                </tr>
              </thead>
              <tbody>
                {sources.map((s, i) => (
                  <tr key={i} className="border-b border-surface-800/50 hover:bg-surface-800/20 transition-colors">
                    <td className="py-3 px-2 text-surface-200 font-medium">{s.source}</td>
                    <td className="py-3 px-2 text-surface-400">{s.type}</td>
                    <td className="py-3 px-2 text-center">
                      <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold ${getStatusBg(s.status)} ${getStatusColor(s.status)}`}>
                        {s.status === "connected" ? "متصل" : s.status === "degraded" ? "مختل" : "قطع"}
                      </span>
                    </td>
                    <td dir="ltr" className="py-3 px-2 text-center text-surface-400 font-mono">{s.latency}</td>
                    <td dir="ltr" className="py-3 px-2 text-center text-surface-400">{s.lastSync}</td>
                    <td dir="ltr" className="py-3 px-2 text-center text-surface-400 font-mono">{s.recordsCount.toLocaleString("en-US")}</td>
                    <td dir="ltr" className="py-3 px-2 text-center">
                      <span className={`font-mono ${(() => {
                        const rate = parseFloat(s.errorRate);
                        if (!Number.isFinite(rate)) return "text-surface-500";
                        if (rate >= 50) return "text-accent-rose";
                        if (rate > 1) return "text-accent-amber";
                        return "text-accent-emerald";
                      })()}`}>
                        {s.errorRate}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      ) : (
        /* Data Quality Issues */
        <Card title="مشکلات کیفیت داده" subtitle="موارد شناسایی شده نیازمند بررسی">
          <div className="space-y-3">
            {issues.map((issue) => (
              <div key={issue.id} className="rounded-lg bg-surface-800/20 p-4">
                <div className="flex items-start justify-between mb-2">
                  <div className="flex items-center gap-2">
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${getSeverityColor(issue.severity)}`}>
                      {issue.severity === "critical" ? "بحرانی" : issue.severity === "major" ? "مهم" : "جزئی"}
                    </span>
                    <span className="text-xs text-surface-500">{issue.source}</span>
                  </div>
                  <span dir="ltr" className="text-[10px] text-surface-600">{issue.detectedAt}</span>
                </div>
                <p className="text-sm text-surface-300 mb-2">{issue.description}</p>
                <div className="flex items-center gap-4 text-[10px] text-surface-500">
                  <span>تعداد رکوردهای affected: {issue.affectedRecords.toLocaleString("en-US")}</span>
                </div>
              </div>
            ))}
          </div>
          {issues.length === 0 && (
            <div className="flex flex-col items-center justify-center py-8 text-surface-600">
              <CheckCircle2 className="size-10 mb-2 text-accent-emerald" />
              <p className="text-sm">همه منابع داده سالم هستند</p>
            </div>
          )}
        </Card>
      )}

      {/* Summary footer — hidden while the aggregate is loading/erroring so the
          page never shows a misleading "0/0 sources" frame. */}
      {!isLoading && !isError && (
      <div className="mt-6 grid grid-cols-2 sm:grid-cols-4 gap-3">
        {[
          { label: "سرویس سالم", value: metrics.filter(m => m.status === "healthy").length.toString() + "/" + metrics.length, icon: CheckCircle2, color: "text-accent-emerald" },
          { label: "منابع متصل", value: sources.filter(s => s.status === "connected").length.toString() + "/" + sources.length, icon: Database, color: "text-accent-cyan" },
          { label: "مشکلات باز", value: issues.filter(i => i.severity !== "minor").length.toString(), icon: AlertTriangle, color: issues.some(i => i.severity === "critical") ? "text-accent-rose" : "text-accent-amber" },
          { label: "رکورد کل", value: sources.reduce((sum, s) => sum + s.recordsCount, 0).toLocaleString("en-US"), icon: HardDrive, color: "text-accent-emerald" },
        ].map((s, i) => {
          const Icon = s.icon;
          return (
            <div key={i} className="rounded-lg bg-surface-800/30 p-3 text-center">
              <Icon className={`inline size-4 mb-1 ${s.color}`} />
              <div className={`text-lg font-bold ${s.color}`}>{s.value}</div>
              <div className="text-[10px] text-surface-500 mt-0.5">{s.label}</div>
            </div>
          );
        })}
      </div>
      )}
    </AppLayout>
  );
}
