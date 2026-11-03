"""AstrBot plugin that replaces the builtin active reply with per-group probabilities."""

import random

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image, Json, Plain
from astrbot.api.star import Context, Star


class ActiveReplyRatePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.warned_builtin_enabled = False
        # Entries are "group id=probability" or "umo=probability". A umo has
        # colons but no "=", so splitting on the last "=" handles both.
        self.rates: dict[str, float] = {}
        for line in config.get("group_probabilities", []):
            key, _, value = str(line).rpartition("=")
            try:
                rate = float(value)
            except ValueError:
                rate = -1.0
            if not key.strip() or not 0 <= rate <= 1:
                logger.warning(f"Ignored invalid group probability entry: {line!r}")
                continue
            self.rates[key.strip()] = rate

    # Default priority runs after the builtin group-context handler (maxsize - 2),
    # so the message is already in the buffered group history, like the builtin.
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def roll_active_reply(self, event: AstrMessageEvent):
        """Roll this group's active reply probability and chime in on a hit.

        Mirrors the builtin possibility_reply flow, but the probability comes
        from this plugin's per-group table instead of one global value.

        Args:
            event: The incoming group message event.

        Yields:
            An LLM request on the session's current conversation when the roll hits.
        """
        umo = event.unified_msg_origin
        if event.is_at_or_wake_command:
            return
        if self.context.get_config(umo=umo)["provider_ltm_settings"][
            "active_reply"
        ].get("enable", False):
            # The builtin still rolls its own global probability; replying here
            # as well would double the chime-ins.
            if not self.warned_builtin_enabled:
                logger.warning(
                    "Builtin active reply is still enabled, so per-group active reply "
                    "is idle. Turn off the builtin active reply to let this plugin take over."
                )
                self.warned_builtin_enabled = True
            return
        messages = list(event.get_messages())
        if not any(isinstance(comp, Plain | Image | Json) for comp in messages):
            return

        rate = self.rates.get(umo, self.rates.get(str(event.get_group_id())))
        if rate is None:
            rate = self.config.get("default_probability", 0.02)
        if random.random() >= rate:
            return

        if not await self.context.get_using_provider_async(umo):
            logger.error("No LLM provider is available, skipped an active reply.")
            return
        cid = await self.context.conversation_manager.get_curr_conversation_id(umo)
        conv = (
            await self.context.conversation_manager.get_conversation(umo, cid)
            if cid
            else None
        )
        if not conv:
            logger.error(
                f"No current conversation in {umo}, skipped an active reply. "
                "Use /new in the group to create one."
            )
            return

        image_urls = []
        for comp in messages:
            if isinstance(comp, Image):
                try:
                    image_urls.append(await comp.convert_to_file_path())
                except Exception:
                    logger.exception("Failed to read an image for an active reply.")
        yield event.request_llm(
            prompt=event.message_str,
            session_id=event.session_id,
            image_urls=image_urls,
            conversation=conv,
        )
