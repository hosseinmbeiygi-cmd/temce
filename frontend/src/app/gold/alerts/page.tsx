"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { getAlertRules, getAlertEvents, seedDefaultRules, deleteAlertRule, updateAlertRule } from "@/lib/goldApi";
import { describeApiError } from "@/lib/api-errors";
import { AlertRuleForm } from "@/components/gold/AlertRuleForm";
import { AlertEventList } from "@/components/gold/AlertEventList";
import { ConfirmDialog } from "@/components/gold/ConfirmDialog";

export default function GoldAlertsPage() {
  const qc = useQueryClient();
  const [tab, setTab] = useState<"rules" | "events">("rules");
  const [pendingDelete, setPendingDelete] = useState<{ id: number; name: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const { data: rules, isError: rulesError, isLoading: rulesLoading } = useQuery({
    queryKey: ["gold", "alerts", "rules"],
    queryFn: getAlertRules,
    refetchInterval: 30_000,
  });

  const { data: events, isError: eventsError, isLoading: eventsLoading } = useQuery({
    queryKey: ["gold", "alerts", "events"],
    queryFn: () => getAlertEvents(7),
    refetchInterval: 30_000,
  });

  const onSeed = async () => {
    setError(null);
    setNotice(null);
    try {
      const inserted = await seedDefaultRules();
      // نتیجه باید صریح نمایش داده شود؛ قبلاً inserted=0 بی‌صدا بود (W4-05).
      setNotice(
        inserted === null
          ? "درخواست درج قوانین پیش‌فرض ثبت شد."
          : inserted === 0
            ? "همهٔ قوانین پیش‌فرض از قبل وجود دارند؛ چیزی درج نشد."
            : `${inserted} قانون پیش‌فرض درج شد.`,
      );
      qc.invalidateQueries({ queryKey: ["gold", "alerts", "rules"] });
    } catch (err) {
      setError(describeApiError(err, "درج قوانین پیش‌فرض ناموفق بود."));
    }
  };

  const confirmDelete = async () => {
    if (!pendingDelete) return;
    setError(null);
    try {
      await deleteAlertRule(pendingDelete.id);
      qc.invalidateQueries({ queryKey: ["gold", "alerts", "rules"] });
    } catch (err) {
      setError(describeApiError(err, "حذف قانون ناموفق بود."));
    } finally {
      setPendingDelete(null);
    }
  };

  const onToggle = async (id: number, enabled: boolean) => {
    setError(null);
    try {
      await updateAlertRule(id, { enabled });
      qc.invalidateQueries({ queryKey: ["gold", "alerts", "rules"] });
    } catch (err) {
      setError(describeApiError(err, "تغییر وضعیت قانون ناموفق بود."));
    }
  };

  return (
    <div className="space-y-6" dir="rtl">
      <div className="flex gap-2 border-b border-zinc-800">
        <button
          onClick={() => setTab("rules")}
          className={`px-4 py-2 text-sm border-b-2 ${
            tab === "rules" ? "border-emerald-500 text-emerald-400" : "border-transparent text-zinc-400"
          }`}
        >
          قوانین ({rules ? rules.length : rulesLoading ? "…" : "—"})
        </button>
        <button
          onClick={() => setTab("events")}
          className={`px-4 py-2 text-sm border-b-2 ${
            tab === "events" ? "border-emerald-500 text-emerald-400" : "border-transparent text-zinc-400"
          }`}
        >
          رویدادها ({events ? events.length : eventsLoading ? "…" : "—"})
        </button>
      </div>

      {(rulesError || eventsError) && (
        <div role="alert" className="rounded-lg border border-rose-800/40 bg-rose-950/20 px-3 py-2 text-xs text-rose-300">
          دریافت دادهٔ هشدارها ناموفق بود؛ لیست خالی به‌معنای «هیچ هشدار» نیست.
        </div>
      )}
      {error && (
        <div className="rounded-lg border border-rose-800/40 bg-rose-950/20 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}
      {notice && (
        <div
          role="status"
          className="rounded-lg border border-emerald-800/40 bg-emerald-950/20 px-3 py-2 text-xs text-emerald-300"
        >
          {notice}
        </div>
      )}

      {tab === "rules" && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          <AlertRuleForm onCreated={() => qc.invalidateQueries({ queryKey: ["gold", "alerts", "rules"] })} />
          <div className="lg:col-span-2 space-y-2">
            <div className="flex justify-between items-center mb-2">
              <h3 className="text-sm font-semibold text-zinc-300">قوانین موجود</h3>
              <button onClick={onSeed} className="text-xs text-amber-400 hover:text-amber-300">
                درج قوانین پیش‌فرض
              </button>
            </div>
            {rulesLoading && (
              <div role="status" aria-label="در حال دریافت قوانین هشدار" className="text-zinc-500 text-sm">
                در حال دریافت قوانین هشدار…
              </div>
            )}
            {!rulesLoading && rulesError && !rules && (
              <div role="alert" className="text-rose-300 text-sm">قوانین هشدار دریافت نشد.</div>
            )}
            {!rulesLoading && !rulesError && (rules ?? []).map((r) => (
              <div key={r.id} className="p-3 rounded border border-zinc-700 bg-zinc-900 flex justify-between">
                <div className="flex-1">
                  <div className="text-sm text-zinc-100 font-semibold">{r.name}</div>
                  <div className="text-xs text-zinc-400 mt-0.5">
                    {r.rule_type} {r.symbol ? `(${r.symbol})` : ""} • threshold: {r.threshold}
                  </div>
                  <div className="text-[10px] text-zinc-500 mt-1">
                    cooldown: {r.cooldown_minutes}min • {r.channel} •{" "}
                    {r.last_fired_at ? `آخرین: ${new Date(r.last_fired_at).toLocaleString("fa-IR")}` : "ارسال نشده"}
                  </div>
                </div>
                <div className="flex flex-col gap-1">
                  <button
                    onClick={() => onToggle(r.id, !r.enabled)}
                    className={`text-xs px-2 py-1 rounded ${
                      r.enabled ? "bg-emerald-700 text-emerald-100" : "bg-zinc-700 text-zinc-300"
                    }`}
                  >
                    {r.enabled ? "فعال" : "غیرفعال"}
                  </button>
                  <button onClick={() => setPendingDelete({ id: r.id, name: r.name })} className="text-xs text-rose-400 hover:text-rose-300">
                    حذف
                  </button>
                </div>
              </div>
            ))}
            {!rulesLoading && !rulesError && rules?.length === 0 && (
              <div className="text-zinc-500 text-sm">قانونی نیست — اولین قانون را بسازید یا پیش‌فرض‌ها را درج کنید.</div>
            )}
          </div>
        </div>
      )}

      {tab === "events" && (
        eventsLoading ? (
          <div role="status" aria-label="در حال دریافت رویدادهای هشدار" className="text-zinc-500 text-sm">
            در حال دریافت رویدادهای هشدار…
          </div>
        ) : eventsError && !events ? (
          <div role="alert" className="text-rose-300 text-sm">رویدادهای هشدار دریافت نشد.</div>
        ) : (
          <AlertEventList
            events={events ?? []}
            onAck={() => qc.invalidateQueries({ queryKey: ["gold", "alerts", "events"] })}
          />
        )
      )}

      <ConfirmDialog
        open={pendingDelete !== null}
        title={`حذف قانون «${pendingDelete?.name ?? ""}»؟`}
        description="این قانون دیگر ارزیابی نمی‌شود و رویدادهای گذشته‌اش باقی می‌مانند."
        confirmLabel="حذف"
        onConfirm={confirmDelete}
        onCancel={() => setPendingDelete(null)}
      />
    </div>
  );
}
