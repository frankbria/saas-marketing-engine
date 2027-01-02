"use client"

import { useRouter } from "next/navigation"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { apiFetch, type Channel, type Draft } from "@/lib/api"

export function ArticleReview({
  productId,
  blog,
  drafts,
}: {
  productId: number
  blog?: Channel
  drafts: Draft[] | null
}) {
  const router = useRouter()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  async function toggle() {
    if (!blog) return
    setBusy(true)
    setError("")
    try {
      await apiFetch(`/channels/${productId}/${blog.id}/approval`, {
        method: "PATCH",
        body: JSON.stringify({ require_approval: !blog.require_approval }),
      })
      router.refresh()
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }
  if (!blog && drafts?.length === 0) return null
  return (
    <section className="grid min-w-0 gap-4 rounded-xl border p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">
          Article review{" "}
          {drafts && (
            <span className="rounded bg-amber-100 px-2 py-1 text-sm text-amber-900">
              {drafts.length} waiting
            </span>
          )}
        </h2>
        <Button size="sm" variant="outline" onClick={() => router.refresh()}>
          Refresh articles
        </Button>
      </div>
      {blog && (
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={blog.require_approval}
            disabled={busy}
            onChange={toggle}
          />
          Require approval before publishing blog articles
        </label>
      )}
      {error && <p role="alert">{error}</p>}
      {!drafts && (
        <p role="alert">Could not load waiting articles. Refresh to retry.</p>
      )}
      {drafts?.map((d) => (
        <Editor key={d.id + "-" + d.revision} draft={d} />
      ))}
    </section>
  )
}

function Editor({ draft }: { draft: Draft }) {
  const router = useRouter()
  const [title, setTitle] = useState(draft.title ?? "")
  const [description, setDescription] = useState(draft.meta_description ?? "")
  const [body, setBody] = useState(draft.body)
  const [html, setHtml] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const changes = {
    ...(title !== (draft.title ?? "") && { title }),
    ...(description !== (draft.meta_description ?? "") && {
      meta_description: description,
    }),
    ...(body !== draft.body && { body }),
  }
  const dirty = Object.keys(changes).length > 0
  const blank = Object.values(changes).some((value) => !value.trim())
  const path = `/content/${draft.product_id}/${draft.id}`
  async function act(action: "save" | "approve" | "reject" | "preview") {
    if (
      action === "reject" &&
      !window.confirm("Reject this article permanently?")
    )
      return
    setBusy(true)
    setError("")
    try {
      const revision = draft.revision
      if (action === "preview") {
        const result = await apiFetch<{ html: string }>(
          path + "/preview?revision=" + revision
        )
        setHtml(result.html)
      } else {
        const save = action === "save"
        await apiFetch(save ? path : path + "/" + action, {
          method: save ? "PATCH" : "POST",
          body: JSON.stringify(save ? { ...changes, revision } : { revision }),
        })
        router.refresh()
      }
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }
  return (
    <details className="min-w-0 border-t pt-3">
      <summary className="cursor-pointer font-medium">
        {draft.title}
        <span className="mt-1 block text-sm font-normal break-words text-muted-foreground">
          Search description — {draft.meta_description || draft.title}
        </span>
      </summary>
      <fieldset disabled={busy} className="mt-4 grid min-w-0 gap-3 text-sm">
        <label>
          Title
          <input
            className="mt-1 block w-full rounded border p-2"
            value={title}
            onChange={(e) => {
              setTitle(e.target.value)
              setHtml("")
            }}
          />
        </label>
        <label>
          Search description
          <textarea
            rows={3}
            className="mt-1 block w-full rounded border p-2"
            value={description}
            placeholder={title}
            onChange={(e) => {
              setDescription(e.target.value)
              setHtml("")
            }}
          />
        </label>
        <label>
          Article (Markdown)
          <textarea
            rows={12}
            className="mt-1 block w-full rounded border p-2"
            value={body}
            onChange={(e) => {
              setBody(e.target.value)
              setHtml("")
            }}
          />
        </label>
        {blank ? (
          <p role="alert">Edited fields cannot be blank.</p>
        ) : (
          dirty && (
            <p>
              Save edits to run the safety check before preview or approval.
            </p>
          )
        )}
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button disabled={!dirty || blank} onClick={() => act("save")}>
            Save edits
          </Button>
          <Button
            variant="outline"
            disabled={dirty}
            onClick={() => act("preview")}
          >
            Preview
          </Button>
          <Button disabled={dirty} onClick={() => act("approve")}>
            Approve for publication
          </Button>
          <Button variant="destructive" onClick={() => act("reject")}>
            Reject
          </Button>
        </div>
        {html && (
          <iframe
            title="Article preview"
            sandbox=""
            srcDoc={html}
            className="h-[65vh] w-full rounded border"
          />
        )}
      </fieldset>
    </details>
  )
}
