import { Badge } from "@nous-research/ui/ui/components/badge";
import { Card, CardContent } from "@nous-research/ui/ui/components/card";
import { Cpu, HardDrive } from "lucide-react";
import { SystemUnavailableNotice } from "@/components/SystemUnavailableNotice";
import type { SystemStats, UpdateCheckResponse } from "@/lib/api";
import { formatBytes, formatDuration } from "./systemPageShared";

/** /system's first-paint state (fork): a loading card that promises no invented numbers, then the
 *  named load failures once every read settled. */
export function SystemLoadState({
  loading,
  failures,
  hasAnyPayload,
  onRetry,
}: {
  loading: boolean;
  failures: string[];
  hasAnyPayload: boolean;
  onRetry: () => void;
}) {
  if (loading) {
    return (
      <Card>
        <CardContent className="py-4">
          <p className="text-sm font-medium">Loading system details…</p>
          <p className="text-sm text-muted-foreground">
            Host and gateway numbers appear only after a successful API
            read. This page will not invent them.
          </p>
        </CardContent>
      </Card>
    );
  }
  return (
    <SystemUnavailableNotice failures={failures} hasAnyPayload={hasAnyPayload} onRetry={onRetry} />
  );
}

/** The Host card's grid of OS / runtime / resource figures; a missing figure reads "—". */
/** "update available" / "latest" beside the Hermes version; nothing when no check applies. */
function HermesUpdateBadge({
  info,
  label,
}: {
  info: UpdateCheckResponse | null;
  label: (info: UpdateCheckResponse) => string;
}) {
  if (!info) return null;
  if (info.update_available) return <Badge tone="warning">{label(info)}</Badge>;
  return info.behind === 0 ? <Badge tone="success">latest</Badge> : null;
}

export function HostStatsGrid({
  stats,
  updateInfo,
  updateLabel,
}: {
  stats: SystemStats;
  updateInfo: UpdateCheckResponse | null;
  updateLabel: (info: UpdateCheckResponse) => string;
}) {
  return (
    <>
    <div className="grid grid-cols-2 sm:grid-cols-3 gap-y-3 gap-x-6 text-sm">
      <div>
        <div className="text-xs uppercase tracking-wider text-muted-foreground">OS</div>
        <div>{stats.os ?? "—"}{stats.os_release ? ` ${stats.os_release}` : ""}</div>
      </div>
      <div>
        <div className="text-xs uppercase tracking-wider text-muted-foreground">Arch</div>
        <div>{stats.arch ?? "—"}</div>
      </div>
      <div>
        <div className="text-xs uppercase tracking-wider text-muted-foreground">Host</div>
        <div className="truncate">{stats.hostname ?? "—"}</div>
      </div>
      <div>
        <div className="text-xs uppercase tracking-wider text-muted-foreground">Python</div>
        <div>{stats.python_impl ?? "—"}{stats.python_version ? ` ${stats.python_version}` : ""}</div>
      </div>
      <div>
        <div className="text-xs uppercase tracking-wider text-muted-foreground">Hermes</div>
        <div className="flex items-center gap-2">
          <span>{stats.hermes_version ? `v${stats.hermes_version}` : "—"}</span>
          <HermesUpdateBadge info={updateInfo} label={updateLabel} />
        </div>
      </div>
      <div>
        <div className="text-xs uppercase tracking-wider text-muted-foreground flex items-center gap-1">
          <Cpu className="h-3 w-3" /> CPU
        </div>
        <div>
          {stats.cpu_count ?? "—"} cores
          {typeof stats.cpu_percent === "number"
            ? ` · ${stats.cpu_percent.toFixed(0)}%`
            : ""}
        </div>
      </div>
      {stats.memory && (
        <div>
          <div className="text-xs uppercase tracking-wider text-muted-foreground">Memory</div>
          <div>
            {formatBytes(stats.memory.used)} / {formatBytes(stats.memory.total)} ({stats.memory.percent}%)
          </div>
        </div>
      )}
      {stats.disk && (
        <div>
          <div className="text-xs uppercase tracking-wider text-muted-foreground flex items-center gap-1">
            <HardDrive className="h-3 w-3" /> Disk
          </div>
          <div>
            {formatBytes(stats.disk.used)} / {formatBytes(stats.disk.total)} ({stats.disk.percent}%)
          </div>
        </div>
      )}
      {typeof stats.uptime_seconds === "number" && (
        <div>
          <div className="text-xs uppercase tracking-wider text-muted-foreground">Uptime</div>
          <div>{formatDuration(stats.uptime_seconds)}</div>
        </div>
      )}
      {stats.load_avg && stats.load_avg.length >= 3 && (
        <div>
          <div className="text-xs uppercase tracking-wider text-muted-foreground">Load avg</div>
          <div>{stats.load_avg.map((n) => n.toFixed(2)).join(" / ")}</div>
        </div>
      )}
    </div>
    {stats && !stats.psutil && (
      <p className="mt-3 text-xs text-muted-foreground">
        Install the <span className="font-mono">psutil</span> extra for
        CPU / memory / disk metrics.
      </p>
    )}
    </>
  );
}
