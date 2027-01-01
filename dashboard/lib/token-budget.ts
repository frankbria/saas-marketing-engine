export function readTokenBudget(data: FormData): number {
  if (data.has("unlimited_budget")) return 0

  const raw = data.get("token_budget_cents_month")
  const cents = typeof raw === "string" && /^\d+$/.test(raw) ? Number(raw) : NaN
  if (!Number.isSafeInteger(cents) || cents < 1) {
    throw new Error("Enter a positive monthly budget in whole cents or choose unlimited spending.")
  }
  return cents
}
