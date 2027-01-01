import Link from "next/link"
import { notFound } from "next/navigation"

import {
  getProduct,
  getQaChecklist,
  getSetupChecklist,
  getSpotCheckQueue,
  getStrategy,
  listChannels,
  pendingArticles,
  listPublishedContent,
  type Channel,
  type ContentItem,
  type Product,
  type QaChecklistItem,
  type SetupChecklistItem,
  type StrategyBrief,
} from "@/lib/api"

import { ArticleReview } from "./article-review"
import { ChannelSetup } from "./channel-setup"
import { ContentCalendar } from "./content-calendar"
import { Funnel } from "./funnel"
import { SignupSettings } from "../signup-url"
import { LaunchChecklist } from "./launch-checklist"
import { ManualCrank } from "./manual-crank"
import { PublishedContent } from "./published-content"
import { QaChecklist } from "./qa-checklist"
import { SmokeTest } from "./smoke-test"
import { SpotCheckQueue } from "./spot-check-queue"
import { StrategyReview } from "./strategy-review"

export const dynamic = "force-dynamic"

export default async function ProductDetailPage({
  params,
}: {
  params: Promise<{ id: string }>
}) {
  const { id } = await params
  const productId = Number(id)
  if (!Number.isInteger(productId)) notFound()

  let product: Product
  try {
    product = await getProduct(productId)
  } catch {
    notFound()
  }

  // The brief 404s until S1.1 has run; treat that as "no strategy yet" rather than an error.
  let brief: StrategyBrief | null = null
  try {
    brief = await getStrategy(productId)
  } catch {
    brief = null
  }

  // Channels + setup checklist exist once S2.6 setup has run; empty until then.
  let channels: Channel[] = []
  let checklist: SetupChecklistItem[] = []
  try {
    ;[channels, checklist] = await Promise.all([
      listChannels(productId),
      getSetupChecklist(productId),
    ])
  } catch {
    channels = []
    checklist = []
  }

  // QA checklist items exist once generation (S3.1) has run at the qa gate; empty until then.
  let qaItems: QaChecklistItem[] = []
  try {
    qaItems = await getQaChecklist(productId)
  } catch {
    qaItems = []
  }

  // Published/retracted items exist once the crank has published (S4.5); empty until then.
  let publishedItems: ContentItem[] = []
  try {
    publishedItems = await listPublishedContent(productId)
  } catch {
    publishedItems = []
  }

  // Spot-check queue (S4.9): items flagged for async review; empty until the crank has generated any.
  let spotCheckItems: ContentItem[] = []
  try {
    spotCheckItems = await getSpotCheckQueue(productId)
  } catch {
    spotCheckItems = []
  }

  return (
    <div className="mx-auto flex min-h-svh w-full max-w-3xl flex-col gap-6 p-6">
      <div className="flex items-center justify-between">
        <Link
          href="/products"
          className="text-sm text-muted-foreground hover:underline"
        >
          ← Products
        </Link>
        <span className="rounded bg-muted px-2 py-0.5 text-xs text-muted-foreground">
          {product.lifecycle_state}
        </span>
      </div>
      <h1 className="text-xl font-medium">{product.name}</h1>

      {["qa", "live", "paused"].includes(product.lifecycle_state) ? (
        <p className="text-sm break-words text-muted-foreground">
          Signup (locked after setup) —{" "}
          {product.external_signup_url ?? "Local checkout"}
        </p>
      ) : (
        <SignupSettings id={productId} url={product.external_signup_url} />
      )}
      <Funnel productId={productId} external={!!product.external_signup_url} />

      <ArticleReview
        productId={productId}
        blog={channels.find((c) => c.type === "blog")}
        drafts={await pendingArticles(productId).catch(() => null)}
      />
      <ContentCalendar productId={productId} />

      {brief ? (
        <StrategyReview product={product} brief={brief} />
      ) : (
        <p className="text-sm text-muted-foreground">
          No strategy brief yet. Generate it before reviewing.
        </p>
      )}

      <ChannelSetup
        productId={productId}
        channels={channels}
        checklist={checklist}
      />

      <SmokeTest
        productId={productId}
        lifecycleState={product.lifecycle_state}
        smokeTestJson={product.smoke_test_json}
      />

      <LaunchChecklist
        productId={productId}
        lifecycleState={product.lifecycle_state}
        launchChecklistJson={product.launch_checklist_json}
        smokePassed={smokePassed(product.smoke_test_json)}
      />

      <QaChecklist
        productId={productId}
        lifecycleState={product.lifecycle_state}
        items={qaItems}
      />

      <ManualCrank
        productId={productId}
        lifecycleState={product.lifecycle_state}
        channels={channels}
      />

      <PublishedContent productId={productId} items={publishedItems} />

      <SpotCheckQueue items={spotCheckItems} />
    </div>
  )
}

// A passing smoke test is the precondition for emitting the launch checklist (S2.8).
function smokePassed(json: string | null): boolean {
  if (!json) return false
  try {
    return (JSON.parse(json) as { passed?: boolean }).passed === true
  } catch {
    return false
  }
}
