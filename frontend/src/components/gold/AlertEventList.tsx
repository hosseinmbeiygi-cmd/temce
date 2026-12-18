"use client";
import React, { useState } from "react";
import type { AlertEvent } from "@/types/gold";
import { ackAlert } from "@/lib/goldApi";
import { describeApiError } from "@/lib/api-errors";

interface Props {
  events: AlertEvent[];
  onAck?: () => void;
  className?: string;
}

export function AlertEventList({ events, onAck, className = "" }: Props) {
  const [ackError, setAckError] = useState("");

  if (events.length === 0) {
    return <div className={`text-zinc-500 text-sm ${className}`}>رویدادی ثبت نشده</div>;
  }

  const handleAck = async (id: number) => {
    setAckError("");
    try {
      await ackAlert(id);
      onAck?.();
    } catch (err) {
      setAckError(describeApiError(err, "علامت‌گذاری رویداد ناموفق بود — دوباره تلاش کنید."));
    }
  };

  return (
    <div className={`space-y-2 ${className}`}>
      {ackError && <div role="alert" className="text-xs text-rose-400">{ackError}</div>}
      {events.map((e) => (
        <div
          key={e.id}
          className={`p-3 rounded border ${
            e.read_at
              ? "border-zinc-800 bg-zinc-900/50 opacity-60"
              : "border-amber-700 bg-amber-950/30"
          }`}
        >
          <div className="flex items-start justify-between">
            <div className="flex-1">
              <div className="text-sm font-semibold text-zinc-100">{e.rule_name}</div>
              <div className="text-xs text-zinc-400 mt-0.5">{e.message}</div>
              <div className="text-[10px] text-zinc-500 mt-1">
                {e.sent_at && new Date(e.sent_at).toLocaleString("fa-IR")} • {e.channel}
              </div>
            </div>
            {!e.read_at && (
              <button
                onClick={() => handleAck(e.id)}
                className="text-xs text-amber-400 hover:text-amber-300 px-2 py-1"
              >
                خواندم
              </button>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}
