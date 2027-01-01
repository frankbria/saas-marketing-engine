import { describe, expect, it } from "vitest"
import { readTokenBudget } from "./token-budget"

describe("new product token budget", () => {
  it.each([null, "", " ", "0", "-1", "1.5", "bad", "9007199254740992"])(
    "rejects %j without explicit unlimited spending",
    (value) => {
      const data = new FormData()
      if (value !== null) data.set("token_budget_cents_month", value)
      expect(() => readTokenBudget(data)).toThrow("whole cents")
    },
  )

  it.each(["1250", "1250.0", "1.25e3"])("keeps %s in whole cents", (value) => {
    const data = new FormData()
    data.set("token_budget_cents_month", value)
    expect(readTokenBudget(data)).toBe(1250)
  })

  it("sends zero only with the unlimited checkbox selected", () => {
    const data = new FormData()
    data.set("unlimited_budget", "on")
    expect(readTokenBudget(data)).toBe(0)
    data.delete("unlimited_budget")
    expect(() => readTokenBudget(data)).toThrow("whole cents")
  })
})
