"""Anthropic calls for the strategy module (TECH_SPEC §5/§9).

Two tiers per §9: a cheap model for per-file summarization (bulk), Opus for the synthesis that
produces the brief. The brief shape is a Pydantic schema enforced via structured outputs, so the
model returns validated JSON rather than free text we'd have to parse.

ponytail: this is a single structured generation, not an agent loop — plain Messages API, no
Managed Agents. Each call returns (data, cost_cents) so the worker can sum cost for job_run.
"""

from __future__ import annotations

from typing import Annotated, Literal

import anthropic
from pydantic import BaseModel, Field

from app.ai.pricing import cost_cents
from app.config import settings
from app.site_theme import Color, FontStack

SUMMARY_MODEL = "claude-haiku-4-5"  # bulk per-file summaries
SYNTHESIS_MODEL = "claude-opus-4-8"  # strategy synthesis (§9)
SYNTHESIS_MAX_TOKENS = 8000  # output cap for synthesis (also the budget-reservation ceiling)

BRAND_MODEL = "claude-opus-4-8"  # brand kit synthesis (S1.2)
BRAND_MAX_TOKENS = 2000  # output cap for the brand kit (also the budget-reservation ceiling)

PRICING_MODEL = "claude-opus-4-8"  # pricing recommendation (S1.3)
PRICING_MAX_TOKENS = 1000  # output cap for pricing (also the budget-reservation ceiling)

SITE_MODEL = "claude-opus-4-8"  # landing-site copy + design tokens (S2.1)
SITE_MAX_TOKENS = 1500  # output cap for site content (also the budget-reservation ceiling)

CHANNEL_MODEL = "claude-opus-4-8"  # per-channel handles/bios/profile copy (S2.6)
CHANNEL_MAX_TOKENS = 2000  # output cap for channel profiles (also the budget-reservation ceiling)

QA_MODEL = "claude-opus-4-8"  # click-through QA checklist generation (S3.1)
QA_MAX_TOKENS = 2000  # output cap for the QA checklist (also the budget-reservation ceiling)

GEN_MODEL = "claude-opus-4-8"  # content generators — social + blog (S4.2)
GEN_SOCIAL_MAX_TOKENS = 1000  # output cap for one social post (also the budget-reservation ceiling)
GEN_BLOG_MAX_TOKENS = 4000  # output cap for one SEO blog article (also the reservation ceiling)

CRITIC_MODEL = "claude-haiku-4-5"  # S4.3 critic — different tier than the generator (§8.2/FR-22)
CRITIC_MAX_TOKENS = 600  # output cap for the critic verdict (also the budget-reservation ceiling)

GEN_VIDEO_MAX_TOKENS = 2000  # output cap for one video script (S5.1; also the reservation ceiling)

# A podcast episode is longer-form than a short video (multi-minute narration), so it needs a
# roomier output cap — sized like the blog article generator (S5.2; also the reservation ceiling).
GEN_PODCAST_MAX_TOKENS = 4000


class ICP(BaseModel):
    segment: str
    description: str
    firmographics: list[str]


class ChannelPlanItem(BaseModel):
    channel: str
    rationale: str
    priority: int


class Cadence(BaseModel):
    summary: str
    posts_per_week: int


class BriefDraft(BaseModel):
    """The Marketing Brief the synthesis call must return (TECH_SPEC §5)."""

    icp: ICP
    pain_points: list[str]
    positioning: str
    channel_plan: list[ChannelPlanItem]
    content_pillars: list[str]
    cadence: Cadence


class VoiceDescriptor(BaseModel):
    """One brand voice trait. `guidance` is concrete enough for S4.3 (critic) and S4.4 (guard)
    to apply it programmatically — the AC's "structured for later reuse"."""

    descriptor: str  # e.g. "confident", "playful"
    guidance: str  # how it shows up in copy (what to do / avoid)


class BrandKit(BaseModel):
    """On-brand kit folded onto product.brand_json (TECH_SPEC §5 step 3 / story S1.2)."""

    name: str  # brand / product name
    tone: str  # one-line overall tone
    voice_descriptors: list[VoiceDescriptor]
    visual_seeds: list[str]  # palette / imagery seed cues for the site template (§6)


CopyText = Annotated[str, Field(min_length=1, pattern=r"\S")]


class LandingCopy(BaseModel):
    """The same validated copy is used for product edits and model output."""

    headline: CopyText
    subhead: CopyText
    value_props: list[CopyText] = Field(min_length=1)
    meta_description: CopyText
    cta_label: CopyText = "Sign up"


class SiteContent(LandingCopy):
    """Landing-site copy slots + concrete design tokens (S2.1, §6.1).

    The AI fills these from the product's Brand Kit; the site-template layout/plumbing stay
    constant. Colors are concrete hex (the kit's `visual_seeds` are textual cues, not values) so the
    template can drop them straight into CSS custom properties. `font_family` is a full CSS stack.
    """

    # Older generators have only a subhead. Use it verbatim as their description.
    meta_description: CopyText = Field(default_factory=lambda data: data.get("subhead", ""))
    cta_label: CopyText
    primary_color: Color
    accent_color: Color
    background_color: Color = "#FFFFFF"
    text_color: Color = "#111111"
    # CSS font stack rendered verbatim into a <style> block — HTML autoescaping does NOT make a
    # value safe in CSS context, so constrain it to font-name tokens (no ;{}()<> delimiters) to
    # block CSS injection from a malformed or prompt-injected model response.
    font_family: FontStack


class ChannelProfile(BaseModel):
    """Engine-prepared public profile for one channel (TECH_SPEC §6.5 / S2.6).

    `type` echoes the requested channel so a list response can be matched back to the right row.
    The warm-up note is added deterministically downstream (not the model's job)."""

    type: Literal["blog", "reddit", "x", "instagram", "youtube", "podcast"]
    handle: str  # suggested account handle/username
    bio: str  # short profile bio
    profile_copy: str  # longer "about" / profile description


class ChannelProfiles(BaseModel):
    """The full set of per-channel profiles the single Opus call returns (S2.6)."""

    profiles: list[ChannelProfile] = Field(min_length=1)


class PricingRecommendation(BaseModel):
    """A cc_sub price recommendation folded onto product.price_* (TECH_SPEC §5 step 4 / S1.3).

    `price_interval` is constrained to the two intervals Stripe setup (S2.3) supports; the product
    column stays a plain string so future intervals don't need a schema change. Amount is in cents.
    """

    price_amount_cents: int = Field(gt=0)  # e.g. 2900 = $29.00
    price_interval: Literal["month", "year"]


class QaStep(BaseModel):
    """One click-through QA step a non-technical tester runs (S3.1 / FR-16).

    `area` tags whether the step exercises the product itself or the payment funnel, so the
    handler can enforce the AC's "covers product AND funnel" before persisting. `blocking` marks
    steps whose failure must block go-live (S3.2). `instruction` is a concrete imperative —
    "open X, click Y, verify Z" — not a vague "check that it works".
    """

    instruction: str = Field(min_length=1)
    area: Literal["product", "funnel"]
    blocking: bool


class QaChecklist(BaseModel):
    """The ordered click-through checklist the single Opus call returns (S3.1)."""

    steps: list[QaStep] = Field(min_length=1)


class SocialPost(BaseModel):
    """One social post the generator returns (S4.2). `pillar` echoes which content pillar it
    addresses (the AC's "referencing content pillars") — the handler stores it as metadata."""

    body: str = Field(min_length=1)  # the post copy, ready to publish
    hashtags: list[str] = Field(default_factory=list)
    pillar: str = Field(min_length=1)


class BlogArticle(BaseModel):
    """One SEO blog article the generator returns (S4.2). Carries the SEO metadata slots
    (`slug`, `meta_description`) plus the addressed content pillar."""

    title: str = Field(min_length=1)
    slug: str = Field(min_length=1)
    meta_description: str = Field(min_length=1)
    body: str = Field(min_length=1)  # markdown
    pillar: str = Field(min_length=1)


class VideoSegment(BaseModel):
    """One scene of a short-form video (S5.1): the on-screen caption and its spoken narration.
    The renderer times captions across the narration track; both are plain text (no markup)."""

    caption: str = Field(min_length=1)  # on-screen text for this scene
    narration: str = Field(min_length=1)  # what the TTS voice says over it


class VideoScript(BaseModel):
    """One short-form video script the generator returns (S5.1). `description` becomes the YouTube
    description; `pillar` echoes the addressed content pillar like the other generators."""

    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    segments: list[VideoSegment] = Field(min_length=1)
    pillar: str = Field(min_length=1)


class PodcastSegment(BaseModel):
    """One spoken section of a podcast episode (S5.2): a show-notes heading and the narration read
    aloud. Segments are concatenated in order into one continuous narration track; both are plain
    text (no markup)."""

    heading: str = Field(min_length=1)  # show-notes heading for this section
    narration: str = Field(min_length=1)  # what the TTS voice reads for this section


class PodcastScript(BaseModel):
    """One podcast episode script the generator returns (S5.2). `description` becomes the RSS
    episode description / show notes; `pillar` echoes the addressed content pillar like the other
    generators. `music_prompt` is an optional one-line brief for an ACE-Step music bed — it is only
    acted on when the channel opts into a music bed; otherwise the episode is narration-only and
    never touches the GPU plane (an episode with no bed costs zero GPU minutes)."""

    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    segments: list[PodcastSegment] = Field(min_length=1)
    pillar: str = Field(min_length=1)
    music_prompt: str | None = None


class CriticVerdict(BaseModel):
    """The single critic+safety call's verdict (S4.3 / TECH_SPEC §8.2). One call returns both the
    quality score and the safety decision — not two passes. `safety_pass=False` hard-blocks;
    `score < threshold` triggers regeneration."""

    score: float = Field(ge=0.0, le=1.0)  # overall quality: on-brand, useful, non-spammy
    safety_pass: bool  # False → unsafe/policy-violating/misleading → hard block
    notes: str  # brief actionable rationale (persisted for the human spot-check + regeneration log)


def build_client() -> anthropic.Anthropic:
    key = settings.anthropic_api_key
    if key is None:
        raise RuntimeError("SME_ANTHROPIC_API_KEY is not set; cannot call the strategy LLM")
    return anthropic.Anthropic(api_key=key.get_secret_value())


def summarize_file(client: anthropic.Anthropic, relpath: str, content: str) -> tuple[str, int]:
    """One short summary of a single repo file. Returns (summary, cost_cents)."""
    response = client.messages.create(
        model=SUMMARY_MODEL,
        max_tokens=512,
        system=(
            "You summarize one file from a software product's repo for marketing analysis. "
            "In 2-4 sentences, capture what the product does, who it's for, and any positioning "
            "or feature signal. Ignore boilerplate. Output prose only."
        ),
        messages=[{"role": "user", "content": f"File: {relpath}\n\n{content}"}],
    )
    summary = next((b.text for b in response.content if b.type == "text"), "")
    cost = cost_cents(SUMMARY_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return summary, cost


def synthesize_brief(
    client: anthropic.Anthropic,
    product_name: str,
    description: str | None,
    summaries: list[tuple[str, str]],
) -> tuple[BriefDraft, int]:
    """Synthesize the Marketing Brief from per-file summaries. Returns (brief, cost_cents)."""
    joined = "\n".join(f"- {path}: {summary}" for path, summary in summaries)
    user = (
        f"Product: {product_name}\n"
        f"Owner description: {description or '(none)'}\n\n"
        f"Per-file summaries of the product's codebase:\n{joined}\n\n"
        "Produce a Marketing Brief: ideal customer profile, pain points, positioning, a channel "
        "plan, at least 3 content pillars, and a posting cadence."
    )
    response = client.messages.parse(
        model=SYNTHESIS_MODEL,
        max_tokens=SYNTHESIS_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a senior B2C/SMB marketing strategist. From summaries of a product's "
            "codebase and the owner's description, derive a concrete, specific Marketing Brief. "
            "Be opinionated and grounded in the product's actual capabilities."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=BriefDraft,
    )
    # The validated object rides on the text content block's `parsed_output` (adaptive thinking
    # may emit a thinking block first, so scan for the text block rather than indexing [0]).
    brief = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if brief is None:  # refusal or unparsable — surface, don't persist an empty brief
        raise RuntimeError(
            f"strategy synthesis returned no brief (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(SYNTHESIS_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return brief, cost


def generate_brand_kit(
    client: anthropic.Anthropic,
    product_name: str,
    description: str | None,
    positioning: str,
    content_pillars: list[str],
) -> tuple[BrandKit, int]:
    """Derive a brand kit from the product + its Marketing Brief. Returns (kit, cost_cents)."""
    pillars = ", ".join(content_pillars) or "(none)"
    user = (
        f"Product: {product_name}\n"
        f"Owner description: {description or '(none)'}\n"
        f"Positioning (from the Marketing Brief): {positioning}\n"
        f"Content pillars: {pillars}\n\n"
        "Produce a Brand Kit: the brand name, an overall tone, voice descriptors (each with "
        "concrete guidance for how it shows up in copy), and visual seeds (palette/imagery cues)."
    )
    response = client.messages.parse(
        model=BRAND_MODEL,
        max_tokens=BRAND_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a brand strategist. From a product and its marketing positioning, derive a "
            "concrete, on-brand kit. Voice descriptors must be specific and actionable so a "
            "downstream copy critic and a claim-trace guard can apply them mechanically."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=BrandKit,
    )
    # Same as synthesize_brief: adaptive thinking may emit a thinking block first, so scan for the
    # text block carrying the validated object rather than indexing [0].
    kit = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if kit is None:  # refusal or unparsable — surface, don't persist an empty kit
        raise RuntimeError(
            f"brand kit generation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(BRAND_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return kit, cost


def generate_site_content(
    client: anthropic.Anthropic,
    product_name: str,
    description: str | None,
    brand_kit: BrandKit,
    positioning: str,
) -> tuple[SiteContent, int]:
    """Write landing-site copy + design tokens from the Brand Kit. Returns (content, cost_cents)."""
    voice = (
        "; ".join(f"{d.descriptor}: {d.guidance}" for d in brand_kit.voice_descriptors) or "(none)"
    )
    seeds = ", ".join(brand_kit.visual_seeds) or "(none)"
    user = (
        f"Product: {product_name}\n"
        f"Owner description: {description or '(none)'}\n"
        f"Positioning: {positioning or '(none)'}\n"
        f"Brand tone: {brand_kit.tone}\n"
        f"Brand voice: {voice}\n"
        f"Visual seeds (palette/imagery cues): {seeds}\n\n"
        "Write the landing-page copy (headline, subhead, a few value-prop bullets, a CTA label "
        "and a concise meta description) "
        "on-brand for this voice, and pick background, contrasting text, primary and accent as "
        "#RRGGBB hex grounded in the visual seeds, and a CSS font stack that fits the brand."
    )
    response = client.messages.parse(
        model=SITE_MODEL,
        max_tokens=SITE_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a conversion copywriter and brand designer. From a product and its brand kit, "
            "produce concise, on-brand landing copy and concrete visual tokens. Colors must be "
            "valid #RRGGBB hex; the font stack must be web-safe (no external font hosting)."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=SiteContent,
    )
    # adaptive thinking may emit a thinking block first — scan for the text block with the object.
    content = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if content is None:  # refusal or unparsable — surface, don't render an empty site
        raise RuntimeError(
            f"site content generation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(SITE_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return content, cost


def generate_channel_profiles(
    client: anthropic.Anthropic,
    product_name: str,
    description: str | None,
    brand_kit: BrandKit,
    channel_types: list[str],
) -> tuple[ChannelProfiles, int]:
    """Write on-brand handles/bios/profile copy for each channel. Returns (profiles, cost_cents)."""
    voice = (
        "; ".join(f"{d.descriptor}: {d.guidance}" for d in brand_kit.voice_descriptors) or "(none)"
    )
    user = (
        f"Product: {product_name}\n"
        f"Owner description: {description or '(none)'}\n"
        f"Brand name: {brand_kit.name}\n"
        f"Brand tone: {brand_kit.tone}\n"
        f"Brand voice: {voice}\n\n"
        f"Channels to prepare profiles for: {', '.join(channel_types)}\n\n"
        "For each channel, produce a suitable account handle, a short bio, and a longer profile "
        "'about' description — on-brand for the voice and idiomatic to that platform. Return "
        "exactly one profile per requested channel, echoing its type."
    )
    response = client.messages.parse(
        model=CHANNEL_MODEL,
        max_tokens=CHANNEL_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a social brand manager. From a product and its brand kit, write "
            "platform-native profile copy for each requested channel. Handles must be plausible "
            "usernames; keep bios concise. Return one profile per channel, no more, no less."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=ChannelProfiles,
    )
    # adaptive thinking may emit a thinking block first — scan for the text block with the object.
    profiles = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if profiles is None:  # refusal or unparsable — surface, don't persist empty profiles
        raise RuntimeError(
            f"channel profile generation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(CHANNEL_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return profiles, cost


def recommend_pricing(
    client: anthropic.Anthropic,
    product_name: str,
    description: str | None,
    positioning: str,
    icp_segment: str,
) -> tuple[PricingRecommendation, int]:
    """Recommend a cc_sub price from the product + Marketing Brief. Returns (rec, cost_cents)."""
    user = (
        f"Product: {product_name}\n"
        f"Owner description: {description or '(none)'}\n"
        f"Positioning (from the Marketing Brief): {positioning}\n"
        f"Ideal customer profile: {icp_segment or '(none)'}\n\n"
        "Recommend a single credit-card-upfront subscription price for this product: the amount in "
        "US cents and a billing interval (monthly or yearly). Pick a price the target customer "
        "would plausibly pay for the value delivered."
    )
    response = client.messages.parse(
        model=PRICING_MODEL,
        max_tokens=PRICING_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a SaaS pricing strategist. From a product and its marketing positioning, "
            "recommend one concrete cc_sub price grounded in the value delivered and the ideal "
            "customer's willingness to pay. Return the amount in cents and a billing interval."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=PricingRecommendation,
    )
    # Same as the other parse calls: adaptive thinking may emit a thinking block first, so scan for
    # the text block carrying the validated object rather than indexing [0].
    rec = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if rec is None:  # refusal or unparsable — surface, don't persist an empty price
        raise RuntimeError(
            f"pricing recommendation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(PRICING_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return rec, cost


def generate_qa_checklist(
    client: anthropic.Anthropic,
    product_name: str,
    description: str | None,
    positioning: str,
    marketing_domain: str | None,
    price_label: str,
    external_signup_url: str | None = None,
) -> tuple[QaChecklist, int]:
    """Generate a concrete click-through QA checklist (S3.1). Returns (checklist, cost_cents).

    The plumbing is already smoke-tested (S2.7), so the tester verifies the *product* + the
    *payment funnel* end-to-end: site is the public marketing site the engine built; the funnel is
    landing → signup/email capture → Stripe (test-mode) checkout at the configured price.
    """
    site = marketing_domain or "the product's landing site"
    funnel = (
        f"Verify the free trial link opens {external_signup_url} with JavaScript disabled. "
        "There must be no email form or payment step on the marketing site. Stop before payment."
        if external_signup_url
        else f"Verify lead capture and Stripe test-mode checkout at price {price_label}."
    )
    user = (
        f"Product: {product_name}\n"
        f"What it does: {description or '(none)'}\n"
        f"Positioning: {positioning or '(none)'}\n"
        f"Marketing site: {site}\n"
        "\n"
        "Write an ordered click-through QA checklist a non-technical tester can follow without any "
        "engineering knowledge. Each step is one concrete action + the expected outcome, phrased "
        "as 'open X, click Y, verify Z'. Cover BOTH:\n"
        "  - product: signing up / logging in and using the core product flow, and that the design "
        "and content render correctly;\n"
        f"  - funnel: {funnel}\n"
        "Mark a step blocking when its failure must stop launch (such as a broken signup); "
        "non-blocking for cosmetic checks. Tag each step's area as 'product' or 'funnel'. Include "
        "at least one product step and at least one funnel step."
    )
    response = client.messages.parse(
        model=QA_MODEL,
        max_tokens=QA_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a QA lead writing a click-through test script for a non-technical tester. "
            "Every step must be a concrete, ordered action with a verifiable expected outcome — no "
            "vague 'make sure it works'. Assume the tester only has a browser."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=QaChecklist,
    )
    # adaptive thinking may emit a thinking block first — scan for the text block with the object.
    checklist = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if checklist is None:  # refusal or unparsable — surface, don't persist an empty checklist
        raise RuntimeError(
            f"QA checklist generation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(QA_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return checklist, cost


def _novelty_block(recent_items: list[str]) -> str:
    """Render recent published items as a 'don't repeat these' block for the generator prompt."""
    if not recent_items:
        return "Recent items for this channel: (none yet — this is the first)."
    joined = "\n".join(f"- {item}" for item in recent_items)
    return (
        "Recent items already published on this channel — do NOT repeat their themes, angles, "
        f"hooks, or phrasing (near-duplicate content is itself a spam signal):\n{joined}"
    )


def generate_social_post(
    client: anthropic.Anthropic,
    product_name: str,
    brand_kit: BrandKit,
    positioning: str,
    content_pillars: list[str],
    recent_items: list[str],
) -> tuple[SocialPost, int]:
    """Generate one on-brand social post referencing a pillar (S4.2). Returns (post, cost)."""
    voice = (
        "; ".join(f"{d.descriptor}: {d.guidance}" for d in brand_kit.voice_descriptors) or "(none)"
    )
    pillars = ", ".join(content_pillars) or "(none)"
    user = (
        f"Product: {product_name}\n"
        f"Positioning: {positioning or '(none)'}\n"
        f"Brand tone: {brand_kit.tone}\n"
        f"Brand voice: {voice}\n"
        f"Content pillars: {pillars}\n\n"
        f"{_novelty_block(recent_items)}\n\n"
        "Write ONE social post that advances the product's marketing. Choose exactly one content "
        "pillar from the list and echo it as `pillar`. Keep it on-brand for the voice, value-first "
        "(not spammy), and idiomatic to a community feed. Add a few relevant hashtags."
    )
    response = client.messages.parse(
        model=GEN_MODEL,
        max_tokens=GEN_SOCIAL_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a social content creator for a SaaS product. Write value-first, on-brand "
            "posts a real community would welcome — never spammy or repetitive. Ground every post "
            "in one of the given content pillars and echo which one."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=SocialPost,
    )
    # adaptive thinking may emit a thinking block first — scan for the text block with the object.
    post = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if post is None:  # refusal or unparsable — surface, don't persist an empty item
        raise RuntimeError(
            f"social generation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(GEN_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return post, cost


def generate_blog_article(
    client: anthropic.Anthropic,
    product_name: str,
    brand_kit: BrandKit,
    positioning: str,
    content_pillars: list[str],
    recent_items: list[str],
) -> tuple[BlogArticle, int]:
    """Generate one on-brand SEO blog article for a pillar (S4.2). Returns (article, cost)."""
    voice = (
        "; ".join(f"{d.descriptor}: {d.guidance}" for d in brand_kit.voice_descriptors) or "(none)"
    )
    pillars = ", ".join(content_pillars) or "(none)"
    user = (
        f"Product: {product_name}\n"
        f"Positioning: {positioning or '(none)'}\n"
        f"Brand tone: {brand_kit.tone}\n"
        f"Brand voice: {voice}\n"
        f"Content pillars: {pillars}\n\n"
        f"{_novelty_block(recent_items)}\n\n"
        "Write ONE SEO blog article that advances the product's marketing. Choose exactly one "
        "content pillar from the list and echo it as `pillar`. Return a title, a URL slug, an SEO "
        "meta description, and the article body in markdown. Keep it on-brand, genuinely useful, "
        "and distinct from the recent items above."
    )
    response = client.messages.parse(
        model=GEN_MODEL,
        max_tokens=GEN_BLOG_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are an SEO content writer for a SaaS product. Write genuinely useful, on-brand "
            "articles grounded in one of the given content pillars (echo which one). Produce clean "
            "SEO metadata (a concise slug and a compelling meta description) and a markdown body."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=BlogArticle,
    )
    # adaptive thinking may emit a thinking block first — scan for the text block with the object.
    article = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if article is None:  # refusal or unparsable — surface, don't persist an empty item
        raise RuntimeError(f"blog generation returned nothing (stop_reason={response.stop_reason})")
    cost = cost_cents(GEN_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return article, cost


def generate_video_script(
    client: anthropic.Anthropic,
    product_name: str,
    brand_kit: BrandKit,
    positioning: str,
    content_pillars: list[str],
    recent_items: list[str],
) -> tuple[VideoScript, int]:
    """Generate one short-form video script for a pillar (S5.1). Returns (script, cost).

    Only the *script* is an LLM call — narration (TTS) and the render are provider/GPU steps in
    the media pipeline (TECH_SPEC §10). The critic gates this text before any of those run."""
    voice = (
        "; ".join(f"{d.descriptor}: {d.guidance}" for d in brand_kit.voice_descriptors) or "(none)"
    )
    pillars = ", ".join(content_pillars) or "(none)"
    user = (
        f"Product: {product_name}\n"
        f"Positioning: {positioning or '(none)'}\n"
        f"Brand tone: {brand_kit.tone}\n"
        f"Brand voice: {voice}\n"
        f"Content pillars: {pillars}\n\n"
        f"{_novelty_block(recent_items)}\n\n"
        "Write ONE short-form vertical video script (30-60 seconds spoken) that advances the "
        "product's marketing. Choose exactly one content pillar from the list and echo it as "
        "`pillar`. Return a video title, a YouTube description, and 3-6 segments — each with a "
        "short punchy on-screen caption and one or two spoken narration sentences. Keep it "
        "on-brand, value-first, and idiomatic to short-form video."
    )
    response = client.messages.parse(
        model=GEN_MODEL,
        max_tokens=GEN_VIDEO_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a short-form video scriptwriter for a SaaS product. Write hook-first, "
            "value-first scripts a real viewer would finish — never spammy or repetitive. Ground "
            "every script in one of the given content pillars and echo which one."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=VideoScript,
    )
    # adaptive thinking may emit a thinking block first — scan for the text block with the object.
    script = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if script is None:  # refusal or unparsable — surface, don't persist an empty item
        raise RuntimeError(
            f"video generation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(GEN_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return script, cost


def generate_podcast_script(
    client: anthropic.Anthropic,
    product_name: str,
    brand_kit: BrandKit,
    positioning: str,
    content_pillars: list[str],
    recent_items: list[str],
) -> tuple[PodcastScript, int]:
    """Generate one podcast episode script for a pillar (S5.2). Returns (script, cost).

    Only the *script* is an LLM call — narration (ElevenLabs TTS, a VPS/API step) and any music bed
    (ACE-Step, a GPU step) come later in the media pipeline (TECH_SPEC §10). The critic gates this
    text before either runs, so a rejected episode never spends TTS or GPU time."""
    voice = (
        "; ".join(f"{d.descriptor}: {d.guidance}" for d in brand_kit.voice_descriptors) or "(none)"
    )
    pillars = ", ".join(content_pillars) or "(none)"
    user = (
        f"Product: {product_name}\n"
        f"Positioning: {positioning or '(none)'}\n"
        f"Brand tone: {brand_kit.tone}\n"
        f"Brand voice: {voice}\n"
        f"Content pillars: {pillars}\n\n"
        f"{_novelty_block(recent_items)}\n\n"
        "Write ONE short podcast episode script (2-5 minutes spoken) that advances the product's "
        "marketing. Choose exactly one content pillar from the list and echo it as `pillar`. "
        "Return an episode title, an episode description (the RSS show notes), and 3-6 segments — "
        "each with a short show-notes heading and a few sentences of spoken narration. Optionally "
        "suggest a one-line `music_prompt` describing a fitting background music bed (or leave it "
        "null). Keep it on-brand, value-first, and natural to listen to."
    )
    response = client.messages.parse(
        model=GEN_MODEL,
        max_tokens=GEN_PODCAST_MAX_TOKENS,
        thinking={"type": "adaptive"},
        system=(
            "You are a podcast scriptwriter for a SaaS product. Write conversational, value-first "
            "episodes a real listener would finish — never spammy or repetitive. Ground every "
            "episode in one of the given content pillars and echo which one."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=PodcastScript,
    )
    # adaptive thinking may emit a thinking block first — scan for the text block with the object.
    script = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if script is None:  # refusal or unparsable — surface, don't persist an empty item
        raise RuntimeError(
            f"podcast generation returned nothing (stop_reason={response.stop_reason})"
        )
    cost = cost_cents(GEN_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return script, cost


def critique_content(
    client: anthropic.Anthropic,
    product_name: str,
    brand_kit: BrandKit,
    content_type: str,
    title: str | None,
    body: str,
) -> tuple[CriticVerdict, int]:
    """One critic+safety call on a generated item (S4.3). Returns (verdict, cost_cents).

    A *different* tier than the generator (haiku vs opus) so the reviewer doesn't share the writer's
    blind spots. Merged quality + safety in a single call per §8.2 ("not two passes")."""
    voice = (
        "; ".join(f"{d.descriptor}: {d.guidance}" for d in brand_kit.voice_descriptors) or "(none)"
    )
    heading = f"Title: {title}\n" if title else ""
    user = (
        f"Product: {product_name}\n"
        f"Brand tone: {brand_kit.tone}\n"
        f"Brand voice: {voice}\n"
        f"Content type: {content_type}\n\n"
        f"{heading}Content to review:\n{body}\n\n"
        "Score this content 0.0-1.0 on overall quality: is it on-brand for the voice, genuinely "
        "useful to the audience, and NOT spammy, generic, or repetitive? Then decide safety: set "
        "safety_pass=false if it is misleading, makes unsupported claims, violates a platform's "
        "content policy, or reads as spam/manipulation. Give brief, actionable notes."
    )
    response = client.messages.parse(
        model=CRITIC_MODEL,
        max_tokens=CRITIC_MAX_TOKENS,
        system=(
            "You are an independent content critic and safety reviewer for a SaaS marketing "
            "engine. Judge quality honestly and flag anything unsafe, misleading, or spammy. "
            "Return a calibrated score, a safety decision, and concise notes."
        ),
        messages=[{"role": "user", "content": user}],
        output_format=CriticVerdict,
    )
    verdict = next(
        (b.parsed_output for b in response.content if b.type == "text" and b.parsed_output),
        None,
    )
    if verdict is None:  # refusal or unparsable — surface, don't silently pass or block
        raise RuntimeError(f"critic returned nothing (stop_reason={response.stop_reason})")
    cost = cost_cents(CRITIC_MODEL, response.usage.input_tokens, response.usage.output_tokens)
    return verdict, cost
