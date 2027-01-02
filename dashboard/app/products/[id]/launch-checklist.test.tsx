import { cleanup, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { LaunchChecklist as LaunchChecklistResult } from "@/lib/api"

import { LaunchChecklist } from "./launch-checklist"

// The component only needs a router to exist; there is no app router outside Next.
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }))

afterEach(cleanup)

const checklist: LaunchChecklistResult = {
  emitted_at: "2026-08-10T12:00:00Z",
  items: [
    { ord: 1, label: "Landing page live", detail: "example.com", ready: true },
    { ord: 2, label: "Checkout tested", detail: "", ready: false },
  ],
}

const emitButton = () =>
  screen.queryByRole("button", { name: "Emit launch checklist" })

describe("LaunchChecklist", () => {
  it("lists the emitted items with their state and detail", () => {
    render(
      <LaunchChecklist
        productId={1}
        lifecycleState="qa"
        launchChecklistJson={JSON.stringify(checklist)}
        smokePassed
      />
    )

    expect(
      screen.getAllByRole("listitem").map((item) => item.textContent)
    ).toEqual(["✅Landing page live— example.com", "⬜Checkout tested"])
    expect(emitButton()).toBeNull() // already emitted: a read-only record
  })

  it("offers the emit button once the smoke test has passed", () => {
    render(
      <LaunchChecklist
        productId={1}
        lifecycleState="setup_done"
        launchChecklistJson={null}
        smokePassed
      />
    )

    expect(emitButton()).not.toBeNull()
    expect(screen.queryByText(/Pass the pre-QA smoke test first/)).toBeNull()
    expect(screen.queryByRole("list")).toBeNull()
  })

  it("explains what is missing when the smoke test has not passed", () => {
    render(
      <LaunchChecklist
        productId={1}
        lifecycleState="setup_done"
        launchChecklistJson={null}
        smokePassed={false}
      />
    )

    expect(emitButton()).toBeNull()
    expect(
      screen.queryByText(/Pass the pre-QA smoke test first/)
    ).not.toBeNull()
  })

  it.each(["{not json", '{"items": "drifted"}'])(
    "renders no list for a malformed payload: %s",
    (launchChecklistJson) => {
      render(
        <LaunchChecklist
          productId={1}
          lifecycleState="qa"
          launchChecklistJson={launchChecklistJson}
          smokePassed
        />
      )

      expect(screen.queryByRole("list")).toBeNull()
    }
  )
})
