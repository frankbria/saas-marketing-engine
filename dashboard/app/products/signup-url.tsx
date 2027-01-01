"use client"

import { useRouter } from "next/navigation"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { updateProduct } from "@/lib/api"

export function SignupUrlField({ url }: { url?: string | null }) {
  return (
    <label className="flex flex-col gap-1 text-sm font-medium">
      External free trial URL (optional)
      <input
        className="w-full rounded-md border bg-transparent px-3 py-2 shadow-sm"
        type="url"
        name="external_signup_url"
        pattern="[Hh][Tt][Tt][Pp][Ss]://.+"
        placeholder="https://example.com/trial"
        defaultValue={url ?? ""}
      />
      <span className="font-normal text-muted-foreground">
        Use an HTTPS link to send visitors directly to the product. Leave blank
        to use email capture and checkout here.
      </span>
    </label>
  )
}

export function SignupSettings({
  id,
  url,
}: {
  id: number
  url: string | null
}) {
  const router = useRouter()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState("")

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const value = String(data.get("external_signup_url") ?? "").trim()
    setBusy(true)
    setMessage("")
    try {
      await updateProduct(id, { external_signup_url: value || null })
      setMessage(
        "Saved. Rebuild the site and rerun smoke testing before launch."
      )
      router.refresh()
    } catch (error) {
      setMessage(
        error instanceof Error
          ? error.message
          : "Could not save the signup URL."
      )
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={save} className="flex flex-col gap-2 rounded-md border p-4">
      <SignupUrlField url={url} />
      <Button className="self-start" type="submit" disabled={busy}>
        {busy ? "Saving…" : "Save signup URL"}
      </Button>
      <p className="text-sm" role="status">
        {message}
      </p>
    </form>
  )
}
