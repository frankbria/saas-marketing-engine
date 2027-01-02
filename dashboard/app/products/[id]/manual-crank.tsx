"use client"

import { useRouter } from "next/navigation"
import { useState } from "react"

import { Button } from "@/components/ui/button"
import { triggerCrank, type Channel, type LifecycleState } from "@/lib/api"

// Mirrors the backend's fan-out filter (`eligible_channels` in modules/crank/crank.py). Kept here
// so the picker offers only channels a crank would actually reach — the API refuses the rest with
// a reason, and an option that always errors is worse than no option.
function isCrankable(channel: Channel): boolean {
  return (
    channel.enabled &&
    channel.autonomous &&
    !channel.paused &&
    channel.connect_state !== "failed"
  )
}

// S4.1.1: run the crank now instead of waiting for the hourly tick and the (weekly by default)
// cadence. Before launch only a held blog can generate.
export function ManualCrank({
  productId,
  lifecycleState,
  channels,
}: {
  productId: number
  lifecycleState: LifecycleState
  channels: Channel[]
}) {
  const router = useRouter()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [queued, setQueued] = useState<number | null>(null)
  const [channelId, setChannelId] = useState<string>("")

  const live = lifecycleState === "live"
  const setup = ["setup_ready", "setup_done", "qa"].includes(lifecycleState)
  const crankable = channels.filter(
    (c) =>
      isCrankable(c) &&
      (live || (setup && c.type === "blog" && c.require_approval))
  )

  async function run() {
    setBusy(true)
    setError(null)
    setQueued(null)
    try {
      const job = await triggerCrank(
        productId,
        !live
          ? crankable[0].id
          : channelId === ""
            ? undefined
            : Number(channelId)
      )
      setQueued(job.job_id)
      router.refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed")
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">Run the crank</h2>
        <div className="flex items-center gap-2">
          {live && crankable.length > 1 && (
            <select
              aria-label="Channel to crank"
              className="rounded-md border bg-background px-2 py-1 text-sm"
              value={channelId}
              disabled={busy}
              onChange={(event) => setChannelId(event.target.value)}
            >
              <option value="">All channels</option>
              {crankable.map((channel) => (
                <option key={channel.id} value={channel.id}>
                  {channel.type}
                </option>
              ))}
            </select>
          )}
          <Button
            type="button"
            variant="outline"
            disabled={busy || crankable.length === 0}
            onClick={run}
          >
            {busy ? "Queueing…" : "Crank now"}
          </Button>
        </div>
      </div>

      {!live && (
        <p className="text-sm text-muted-foreground">
          {crankable.length
            ? "Draft a blog article for review. Approved articles wait for launch."
            : "Before launch, enable blog approval in setup or QA to draft an article."}
        </p>
      )}

      {live && crankable.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No channel is eligible to crank. A channel must be enabled,
          autonomous, unpaused, and not in a failed connection state.
        </p>
      )}

      {live && crankable.length > 0 && (
        <p className="text-sm text-muted-foreground">
          Generates now, off-cadence — this does not shift the next scheduled
          crank. Articles requiring approval wait for review before normal
          pacing.
        </p>
      )}

      {error && <p className="text-sm text-destructive">{error}</p>}

      {queued !== null && (
        <p className="text-sm text-muted-foreground">
          Queued as job <span className="font-mono">#{queued}</span>.
        </p>
      )}
    </section>
  )
}
