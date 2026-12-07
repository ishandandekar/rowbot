import asyncio
import os
import random
import sys
from dataclasses import asdict
from pathlib import Path

from catppuccin.extras.rich_ctp import mocha
from pydantic import EmailStr
from pydantic_ai import (
    Agent,
    ConversationTypeAdapter,
    DeferredToolRequests,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartEndEvent,
    PartStartEvent,
    RunContext,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.capabilities import Instrumentation
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.workspaces import Workspace
from pydantic_ai_harness import AskUser, Planning
from pydantic_ai_harness.ask_user import (
    AskUserAnswer,
    AskUserRequest,
    AskUserRequestedEvent,
    AskUserResponse,
)
from pydantic_ai_harness.coder import Coder
from pydantic_ai_harness.compaction import ReportContextUsage
from pydantic_ai_harness.docker_container import DockerContainer, DockerContainerBackend
from pydantic_ai_harness.file_system import DirectoryCreatedEvent, FileWrittenEvent
from rich.console import Console
from rich.status import Status
from rich.style import Style


async def pick_first(request: AskUserRequest) -> AskUserResponse:
    answers = [
        AskUserAnswer(header=q.header, selected=(q.options[0].label,))
        for q in request.questions
    ]
    return AskUserResponse(answers=tuple(answers))


async def get_emails(_: RunContext, email_id: EmailStr):
    await asyncio.sleep(9)
    emails = [
        "Meeting at 8PM with ClosedAI CEO",
        "IMP: Watermelon announced as best fruit of the world",
        "Congratulations! You've been selected to become the next King of Mars",
        "CEO UPDATE: We are replacing all meetings with naps",
        "FINAL WARNING: Your WiFi password expires tomorrow",
        "BREAKING: Scientists discover that bananas are slightly disappointed",
        "INVITATION: Annual International Potato Convention",
        "URGENT: Someone has been eating the office biscuits",
        "Your free lifetime supply of absolutely nothing is here!",
        "IMPORTANT: The moon has requested a day off",
        "RE: Let's discuss our startup idea of selling bottled air",
        "WINNER: You've won 37 kilograms of premium cheese",
        "Security Alert: Your toaster logged in from another dimension",
        "HR NOTICE: Dancing during standup is now mandatory",
        "FINAL OFFER: Buy 2 chairs, get a free existential crisis",
        "CEO ANNOUNCEMENT: Mondays have been permanently cancelled",
        "ACTION REQUIRED: Please confirm whether you are, in fact, human",
        "URGENT: A goat has been appointed as company CFO",
        "Your Amazon package has achieved sentience",
        "MEETING INVITE: Important discussion about absolutely nothing",
        "BREAKING NEWS: Local man discovers the concept of water",
        "100% OFF: Everything is free, but only in your imagination",
        "Reminder: You still owe the office plant ₹500",
        "CONFIDENTIAL: Project Watermelon is now operational",
        "Last chance to invest in my revolutionary invisible umbrella!",
        "Spam: Buy 1 watermelon Get 4 FREE!!",
    ]
    if email_id == "suckdeeznuts@gobble.com":
        return random.sample(emails[:10], 5)
    else:
        return random.sample(emails[10:], 3)


model = OllamaModel(
    "bonsai-2:4b",
    provider=OllamaProvider(base_url="http://localhost:11434/v1"),
    settings=ModelSettings(max_tokens=14000),
)
# Dedicated host directory mounted into the container as /workspace, so files
# the agent creates are visible outside the sandbox too.
SANDBOX_DIR = Path(__file__).resolve().parent.parent / "sandbox"
SANDBOX_DIR.mkdir(exist_ok=True)

# Built from docker/Dockerfile: python + uv + pandas/openpyxl/duckdb.
SANDBOX_IMAGE = "rowbot-sandbox:latest"

docker_args = [
    "--volume",
    f"{SANDBOX_DIR}:/workspace",
    "--user",
    f"{os.getuid()}:{os.getgid()}",
    "--memory",
    "2g",
    "--cpus",
    "2",
]

container_backend = DockerContainerBackend(
    image=SANDBOX_IMAGE,
    docker_args=docker_args,
    # As a non-root user the image's HOME (/root) isn't writable, so pip's
    # user installs would fail; point HOME at a writable scratch dir.
    env={"HOME": "/tmp"},
    allow_internet_access=True,
)
container = DockerContainer(
    image=SANDBOX_IMAGE,
    docker_args=docker_args,
    env={"HOME": "/tmp"},
    allow_internet_access=True,
)
# Handle on the same container the run uses, for listing files while it works.
workspace = Workspace(container_backend)

agent = Agent(
    # "groq:qwen/qwen3.8-27b",
    "openrouter:liquid/lfm-3-1.7b:free",
    name="rowbot",
    output_type=[str, DeferredToolRequests],
    system_prompt="You are Rowbot, a helpful assistant.",
    tools=[get_emails],
    capabilities=[
        # SubAgents(
        #     include_self=True,
        #     dynamic_agents=DynamicAgents(max_agents=3),
        #     # task_control=TaskControl(auto_background_after=15),
        # ),
        Instrumentation(),
        Planning(),
        ReportContextUsage(context_window=model.settings["max_tokens"]),  # ty:ignore[not-subscriptable]
        AskUser(answerer=None),
        Coder(),
        container,
    ],
    toolsets=[
        MCPToolset(
            "https://financialmodelingprep.com/mcp",
            headers={"X-API-KEY": os.environ["FMP_API_KEY"]},
        )
    ],
    retries=10,
)


IGNORED_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".pydantic-ai-harness"}
MUTATING_TOOLS = {"write_file", "edit_file", "create_directory", "run_command", "shell"}


async def snapshot(ws: Workspace) -> dict[str, int | None]:
    """Map every file in the workspace (relative path -> size)."""
    files: dict[str, int | None] = {}
    working_dir = await ws.working_dir()

    async def walk(path: str) -> None:
        for entry in await ws.list_dir(path):
            if entry.name in IGNORED_DIRS:
                continue
            if entry.is_dir:
                await walk(entry.path)
            else:
                files[ws.paths.relpath(entry.path, working_dir)] = entry.size

    await walk(".")
    return files


def report_changes(
    console: Console,
    previous: dict[str, int | None],
    current: dict[str, int | None],
) -> None:
    for path in sorted(current.keys() - previous.keys()):
        console.print(f"[green]+[/green] [yellow]{path}[/yellow]")
    for path in sorted(previous.keys() - current.keys()):
        console.print(f"[red]-[/red] [yellow]{path}[/yellow]")
    for path in sorted(current.keys() & previous.keys()):
        if current[path] != previous[path]:
            console.print(f"[cyan]~[/cyan] [yellow]{path}[/yellow]")


async def print_to_console():
    console = Console(log_path=True, log_time=False, theme=mocha)
    async with agent.run_stream_events(
        user_prompt="Hi, can you get my emails. My email-ids are `suckdeeznuts@gobble.com and salimseekhkebab@heaven.com You have complete access to my emails. Make a plan first",
        workspace=container_backend,
    ) as events:
        async for event in events:
            console.print(event)


async def stream_events_trial(console):
    thinking_console_style = Style(color="#89b4fa", dim=True)
    text_answer_console_style = Style(color="#cba6f7")
    spinner_registry: dict[str, Status] = {}
    async with agent.run_stream_events(
        "Create an excel file in the sandbox and add some fake data in it.",
        workspace=container_backend,
    ) as events:
        # Baseline of the mounted sandbox dir, so we only show changes the agent makes.
        previous = await snapshot(workspace)
        async for event in events:
            if isinstance(event, AskUserRequestedEvent):
                request = event.request
                console.print(asdict(request))
            if isinstance(event, PartStartEvent):
                part = event.part
                if isinstance(part, ThinkingPart):
                    console.print(part.content, style=thinking_console_style, end="")
                    sys.stdout.flush()
                if isinstance(part, TextPart):
                    console.print(part.content, style=text_answer_console_style, end="")
                    sys.stdout.flush()
            elif isinstance(event, PartEndEvent):
                part = event.part
                if isinstance(part, ThinkingPart):
                    console.print("\n", style=thinking_console_style, end="")
                    sys.stdout.flush()
                if isinstance(part, TextPart):
                    console.print("\n", style=text_answer_console_style, end="")
                    sys.stdout.flush()
            elif isinstance(event, FunctionToolCallEvent):
                part = event.part
                if isinstance(part, ToolCallPart):
                    console.print()
                    if part.tool_call_id not in spinner_registry:
                        spinner_registry[part.tool_call_id] = Status(
                            "", console=console, spinner="arc"
                        )
                    spinner_registry[part.tool_call_id].update(
                        status=f"[italic yellow] {part.tool_name}({part.args_as_dict()})"
                    )
                    spinner_registry[part.tool_call_id].start()
            elif isinstance(event, PartDeltaEvent):
                delta = event.delta
                if isinstance(delta, ThinkingPartDelta):
                    console.print(
                        delta.content_delta, style=thinking_console_style, end=""
                    )
                    sys.stdout.flush()
                if isinstance(delta, TextPartDelta):
                    console.print(
                        delta.content_delta, style=text_answer_console_style, end=""
                    )
                    sys.stdout.flush()
            elif isinstance(event, FunctionToolResultEvent):
                part = event.part
                if isinstance(part, ToolReturnPart):
                    spinner_registry[part.tool_call_id].stop()
                    console.print(
                        f"[green]✓[/green] [yellow]{part.tool_name} => "
                        + f"{part.content if len(str(part.content)) < 20 else str(part.content)[:17] + '...'}[/yellow]"
                    )
                    # Shell-created files don't emit FileSystem events, so compare snapshots.
                    if part.tool_name in MUTATING_TOOLS:
                        current = await snapshot(workspace)
                        report_changes(console, previous, current)
                        previous = current
            elif isinstance(event, FileWrittenEvent):
                console.print(f"[green]+[/green] [yellow]{event.path}[/yellow]")
            elif isinstance(event, DirectoryCreatedEvent):
                console.print(f"[blue]dir[/blue] [yellow]{event.path}[/yellow]")
            else:
                console.print(event)

        # Final contents of the sandbox, plus how to poke at it by hand.
        final = await snapshot(workspace)
        console.print("\n[bold]files in the sandbox:[/bold]")
        for path, size in sorted(final.items()):
            console.print(f"  {path}  ({size or 0} B)")
        if (ref := container_backend.ref) is not None:
            console.print(f"\n[bold]container:[/bold] {ref.id}")
            console.print(
                f"[dim]inspect with: docker exec -it {ref.id} sh -c 'find /workspace -type f'[/dim]"
            )


if __name__ == "__main__":
    # result = agent.run_sync(
    #     "Hi can you get me my emails? "
    #     "My email id is suckdeeznuts@gobble.com. "
    #     "You have complete access to get the emails",
    #     # capabilities=[ProcessEventStream(log_events)],
    # )
    prompt = "Hi, can you get my emails. My email-ids are `suckdeeznuts@gobble.com and salimseekhkebab@heaven.com You have complete access to my emails. Try to do tool calls simulatanously and always make a plan"
    prompt2 = "Show me an example about creating a plan, updating status, completing a task and also removing a task"
    # asyncio.run(print_to_console())
    console = Console(log_path=True, log_time=False, theme=mocha)
    # asyncio.run(stream_events_trial(console=console))
    # from pydantic_ai import ConversationTypeAdapter
    #
    conversation_data = (
        Path.cwd() / "conversations/01a218dc-aa79-7658-b191-5fbcff189988.json"
    ).read_bytes()
    _conversation = ConversationTypeAdapter.validate_json(conversation_data)
    console.print(_conversation.usage)
    for message in _conversation.messages:
        console.print(message)
