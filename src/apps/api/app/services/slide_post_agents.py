"""Choose the Slider provider from the immutable media the creator is editing."""

from dataclasses import replace

from app.agents._runtime import AgentSpec
from app.agents.copilot_tools import ToolsEditCopilotAgent
from app.agents.edit_copilot import EditCopilotAgent
from app.agents.model_registry import SOL, SONNET
from app.agents.slide_post_composer import SlidePostComposerAgent
from app.schemas.slide_picture_direction import ProposedSlidePictureDirection


def photos_only(media) -> bool:
    return bool(media) and all(item.kind == "image" for item in media)


def photo_spec(spec: AgentSpec) -> AgentSpec:
    return replace(
        spec,
        model=SOL,
        fallback_models=(SONNET,),
        max_attempts=1,
        thinking_budget=None,
        thinking_level="low",
        fallback_on_terminal_error=False,
        sensitive_io=True,
    )


PHOTO_VOICE = (
    "Follow the creator's voice and examples across the whole post. Default to short, direct "
    "lines in their own register. For a personal post, write as the creator. Use their facts "
    "and phrasing, never invent feelings, dialogue or experiences. Do not narrate the camera, "
    "label obvious scenery or introduce each photo. Let a thought continue across slides. "
    "If asked for context, pick concrete details that matter to this story. "
    "For a dry voice use understatement. For minimal copy use just a few words. "
    "Keep accessibility descriptions separate from on-photo copy. "
)


class PhotoCopilot(ToolsEditCopilotAgent):
    spec = replace(
        photo_spec(EditCopilotAgent.spec),
        prompt_version=EditCopilotAgent.spec.prompt_version + "-photo3",
    )

    def rules_prompt(self, input):
        rules = super().rules_prompt(input) + (
            "\n"
            + PHOTO_VOICE
            + "Consider every requested photo. Prefer one distinct, useful line per photo. "
            "Leave a photo clear if copy would repeat, guess, obscure faces or add filler. "
            "For more facts in a follow-up, carry the public topic forward and quote the current "
            "request in research_request. For styling alone patch existing text directly. "
            "Design text automatically, respecting explicit preferences. Use negative space and "
            "consistent margins. Choose cream #FFFCF3 or dark #1C2330 for contrast. "
            "Use one font family across all slides, including the cover. Inherit the post font "
            "or default to DM Sans. Omit font_family unless the creator asks for a font change. "
            "Use size for hierarchy, around 44px for details and up to 60px for a title. "
            "Keep the photos and layout intact unless explicitly asked to change them."
        )
        if input.variant_snapshot.get("picture_direction_version") == 1:
            rules += (
                "\nSTICKER IDEAS: An explicit sticker request can also use picture_direction. "
                "For stickers only, when no slide numbers were given, choose up to four photos "
                "where one small accent adds something. Use their story, prior requests, colours, "
                "and visible specifics to design a coherent set of distinct cutouts. Choose one "
                "strong silhouette per subject, shared palette, medium and edge treatment. "
                "Pick a clear corner per sticker, away from faces, handwriting, text and other "
                "artwork. Skip decorated photos. Avoid generic decoration, lettering, invented "
                "logos and numbers. Quote the actual request. This offers ideas for review only."
            )
        return rules

    def tool_request(self, input):
        request = super().tool_request(input)
        if input.variant_snapshot.get("picture_direction_version") == 1:
            reply = next(tool for tool in request.tools if tool.name == "reply")
            schema = ProposedSlidePictureDirection.model_json_schema()
            schema["properties"]["slides"]["items"] = schema.pop("$defs")["ProposedSlidePicture"]
            reply.parameters["properties"]["picture_direction"] = schema
            request = request.model_copy(update={"cache_key": request.cache_key + ":picture-v2"})
        return request


class PhotoComposer(SlidePostComposerAgent):
    spec = photo_spec(SlidePostComposerAgent.spec)


def chat_agent(client, draft):
    return PhotoCopilot(client) if photos_only(draft.slides) else EditCopilotAgent(client)


def composer_agent(client, agent_input):
    return (
        PhotoComposer(client) if photos_only(agent_input.media) else SlidePostComposerAgent(client)
    )
