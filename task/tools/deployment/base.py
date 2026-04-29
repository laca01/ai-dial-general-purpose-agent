import json
from abc import ABC, abstractmethod
from typing import Any, Optional

from aidial_client import AsyncDial
from aidial_sdk.chat_completion import Message, Role, CustomContent
from pydantic import StrictStr

from task.tools.base import BaseTool
from task.tools.models import ToolCallParams


class DeploymentTool(BaseTool, ABC):

    def __init__(self, endpoint: str):
        self.endpoint = endpoint

    @property
    @abstractmethod
    def deployment_name(self) -> str:
        pass

    @property
    def tool_parameters(self) -> dict[str, Any]:
        return {}

    @property
    def system_prompt(self) -> Optional[str]:
        """Override in subclasses to prepend a system message to every request."""
        return None

    async def _execute(self, tool_call_params: ToolCallParams) -> str | Message:
        #TODO:
        # 1. Load arguments with `json`
        # 2. Get `prompt` from arguments (by default we provide `prompt` for each deployment tool, use this param name as standard)
        # 3. Delete `prompt` from `arguments` (there can be provided additional parameters and `prompt` will be added
        #    as user message content and other parameters as `custom_fields`)
        # 4. Create AsyncDial client (api_version is 2025-01-01-preview)
        # 5. Call chat completions with:
        #   - messages (here will be just user message. Optionally, in this class you can add system prompt `property`
        #     and if any deployment tool provides system prompt then we need to set it as first message (system prompt))
        #   - stream it
        #   - deployment_name
        #   - extra_body with `custom_fields` https://dialx.ai/dial_api#operation/sendChatCompletionRequest (last request param in documentation)
        #   - **self.tool_parameters (will load all tool parameters that were set up in deployment tools as params, like
        #     `top_p`, `temperature`, etc...)
        # 6. Collect content and it to stage, also, collect custom_content -> attachments and if they are present add
        #    them to stage as attachment as well
        # 7. Return Message with tool role, content, custom_content and tool_call_id

        arguments = json.loads(tool_call_params.tool_call.function.arguments)
        prompt = arguments.get("prompt")
        # Use pop so a missing "prompt" key never raises KeyError
        arguments.pop("prompt", None)

        messages = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.append({"role": "user", "content": prompt})

        # Use AsyncDial as an async context manager to ensure the underlying
        # HTTP session is properly closed even if an exception is raised.
        async with AsyncDial(
            base_url=self.endpoint,
            api_key=tool_call_params.api_key,
            api_version='2025-01-01-preview',
        ) as client:
            stream = await client.chat.completions.create(
                messages=messages,
                stream=True,
                deployment_name=self.deployment_name,
                extra_body={
                    "custom_fields": {
                        "configuration": {**arguments}
                    }
                },
                **self.tool_parameters,
            )

            content = ''
            attachments = []
            async for chunk in stream:
                if chunk.choices and len(chunk.choices) > 0:
                    delta = chunk.choices[0].delta
                    if delta:
                        if delta.content:
                            tool_call_params.stage.append_content(delta.content)
                            content += delta.content
                        if delta.custom_content and delta.custom_content.attachments:
                            chunk_attachments = delta.custom_content.attachments
                            attachments.extend(chunk_attachments)

                            for attachment in chunk_attachments:
                                tool_call_params.stage.add_attachment(
                                    type=attachment.type,
                                    title=attachment.title,
                                    data=attachment.data,
                                    url=attachment.url,
                                    reference_url=attachment.reference_url,
                                    reference_type=attachment.reference_type,
                                )

        # Only populate custom_content when there are actual attachments to
        # avoid sending an empty structure to the caller.
        custom_content: Optional[CustomContent] = (
            CustomContent(attachments=attachments) if attachments else None
        )

        return Message(
            role=Role.TOOL,
            content=StrictStr(content),
            custom_content=custom_content,
            tool_call_id=StrictStr(tool_call_params.tool_call.id),
        )
