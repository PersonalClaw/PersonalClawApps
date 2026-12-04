"""Every app declares the core features it relies on, by names PersonalClaw offers.

An approval prompt's answers come from PersonalClaw (``approval_brief_for(event)["answers"]``), so
an app whose prompt offers them works only on a PersonalClaw that hands them over. Telegram
Channel's update that offered them installed on a PersonalClaw built before them, every approval on
the channel then arrived as a notice with nothing to press, and nothing had checked the update
fitted that PersonalClaw. An app names the core features it relies on in ``requiresCoreFeatures``,
and PersonalClaw refuses to review, install, update or switch on one it cannot host.

The rails over every bundle, against the installed core:

1. every name an app declares is a core feature the installed PersonalClaw offers: a misspelt name,
   or one from a PersonalClaw that does not exist yet, would make the app installable nowhere;
2. every app whose shipped code reads the approval brief's answers declares ``approval-answers``;
3. every app whose shipped code downloads with ``personalclaw.sdk.net.open_url`` declares
   ``guarded-download``: on a PersonalClaw without it the app would not load at all;
4. every app whose shipped code gives or reads a chat's Trust for a conversation it runs itself
   (``answer_in_chat``, ``chat_grant`` from ``personalclaw.sdk.channel``) declares ``chat-trust``:
   on a PersonalClaw without it the app would not load at all;
5. every app whose shipped code links a chat on its channel or asks which channel a chat is on
   (``link_channel(…, provider=…)``, ``set_channel_link(…, channel_provider=…)``,
   ``get_channel_provider``) declares ``links-name-their-channel``: on a PersonalClaw without it
   the link is refused, and a chat resumed or imported there is linked nowhere;
6. every app whose shipped code saves a conversation's turns or takes lines into a chat with where
   they came from (``save_conversation_turn``, ``arrived_on`` from ``personalclaw.sdk.channel``)
   declares ``turns-name-their-channel``, and every turn it saves names its sender and its channel
   (``source_user=``, ``source_channel=``): memory takes a line as the owner's own words only when
   its sender is the owner its channel keeps, so a turn saved without them is nobody's, and on a
   PersonalClaw without the feature the save is refused.
7. every app whose shipped code offers a message to core's answer to the Morning triage digest
   (``services.answer_channel_reply``) declares ``digest-replies``: on a PersonalClaw without it the
   services handle has no such method, so every direct message the app offers would fail;
8. every app whose shipped code asks PersonalClaw's deny-list about a call before it approves or
   asks about it (``screen_tool_call`` from ``personalclaw.sdk.channel``) declares
   ``tool-call-screen``: on a PersonalClaw without it the app would not load at all;
9. every app whose shipped code reads a model's stream inside ``closing_stream`` (imported from
   ``personalclaw.sdk.model``) declares ``closing-streams``: on a PersonalClaw without it the app
   would not load at all;
10. every app whose shipped code saves a conversation's turns runs them itself, so it names whose
    message each turn answers (``turn_asked_by`` from ``personalclaw.sdk.channel``) and declares
    ``turns-name-who-asked``: what the turn's tools would change of the owner's memory waits for
    her own word unless she sent it, and on a PersonalClaw without the feature the app does not
    load.
11. every app whose shipped code claims a message before it acts on it (``claim_message`` from
    ``personalclaw.sdk.channel``), so a delivery of it made again changes nothing, declares
    ``messages-run-once``: on a PersonalClaw without it the app would not load at all.
12. every app whose shipped code reads its provider's own wire through ``until_terminal``
    (imported from ``personalclaw.sdk.model``) declares ``cut-off-answers``: on a PersonalClaw
    without it the app would not load at all.
13. every app whose shipped code asks PersonalClaw's blocking hooks about a call before it
    approves or asks about it (``ask_pre_tool_hooks`` from ``personalclaw.sdk.channel``) declares
    ``pre-tool-hooks``: on a PersonalClaw without it the app would not load at all. And every app
    that screens a call its own turn asks about (rail 8) runs that turn's approvals itself, so it
    asks the hooks too, at the step every path in PersonalClaw asks them.
14. every app whose shipped code hands PersonalClaw the owner's instruction beside a message's
    words (``IncomingMessage(…, instruction=…)`` from ``personalclaw.sdk.inbox``) declares
    ``message-instructions``: on a PersonalClaw without it the message has no such field, so
    every poll that carries one fails.
15. every app whose shipped code opens an HTTP client the egress guard is inside, or asks the
    guard itself (``http_client``, ``sync_http_client``, ``http_session`` or ``RequestGuard`` from
    ``personalclaw.sdk.net``), declares ``guarded-clients``: on a PersonalClaw without it the app
    would not load at all.
16. every app whose shipped code declares the reasoning-effort levels of the models it lists
    (``ModelInfo(…, efforts=…)``, ``register_branded_app(…, efforts_of=…)``, a curated row's
    ``efforts``, or the levels core's own wire sends through ``wire_efforts`` from
    ``personalclaw.sdk.model``) declares ``model-efforts``: on a PersonalClaw without it the app
    would not load, or its listing would fail, and no composer would read the levels.
17. every app whose shipped code asks which models take adaptive thinking (``thinks_adaptively``
    from ``personalclaw.sdk.model``) declares ``adaptive-thinking``: on a PersonalClaw without it
    the app would not load at all.
18. every app that reads the waiting list (``/api/waiting`` in its manifest's ``permissions.api``
    or in its shipped code) declares ``waiting-list``, and every app that reads the running list
    (``/api/running``) declares ``running-list``: on a PersonalClaw without them the route is not
    there, and the app would read nothing where everything waiting on you or running should be.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))  # for apps_testkit

from apps_testkit import sdk_contract  # noqa: E402

pytestmark = pytest.mark.quick

BUNDLES = sorted(manifest.parent for manifest in ROOT.glob("*/app.json"))

#: The apps whose prompts offer the brief's answers as this rail lands: a reader the scan stopped
#: recognising would leave rail 2 checking nothing.
KNOWN_READERS = {"telegram-channel", "slack-channel", "discord-channel", "email-channel"}

#: The apps that download with ``open_url``, for rail 3 the same way.
KNOWN_DOWNLOADERS = {"diarization-onnx"}

#: The apps that keep a conversation's Trust in PersonalClaw's chat for it, for rail 4.
KNOWN_CHAT_TRUSTERS = {"slack-channel"}

#: What a channel imports to give and read the chat's Trust (rail 4).
_CHAT_TRUST_NAMES = frozenset({"answer_in_chat", "chat_grant"})

#: The apps that link a chat on their own channel, for rail 5.
KNOWN_CHANNEL_LINKERS = {"slack-channel"}

#: The apps that save a conversation's turns or take lines into a chat themselves, for rail 6.
KNOWN_TURN_WRITERS = {"slack-channel"}

#: What a channel calls to save its turns or record where a line came from (rail 6).
_TURN_SOURCE_NAMES = frozenset({"save_conversation_turn", "arrived_on"})

#: The apps that offer their direct messages to core's answer to the Morning triage digest, for
#: rail 7.
KNOWN_DIGEST_ANSWERERS = {"slack-channel"}

#: The apps that ask PersonalClaw's deny-list about a call before they approve or ask, for rail 8.
KNOWN_SCREENERS = {"slack-channel"}

#: The apps that read a model's stream inside ``closing_stream``, for rail 9.
KNOWN_STREAM_CLOSERS = {"bedrock-models", "code-review", "issue-radar", "slack-channel"}

#: The apps that claim each message before they act on it, for rail 11.
KNOWN_CLAIMERS = {"email-channel", "slack-channel"}

#: The apps that read their provider's own wire through ``until_terminal``, for rail 12.
KNOWN_TERMINAL_READERS = {"bedrock-models"}

#: The apps that ask PersonalClaw's blocking hooks about a call before they approve or ask, for
#: rail 13.
KNOWN_HOOK_ASKERS = {"slack-channel"}

#: The apps that hand over the owner's instruction beside a message's words, for rail 14.
KNOWN_INSTRUCTION_CARRIERS = {"mail-inbox"}

#: The apps that open an HTTP client the egress guard is inside, for rail 15: one per kind.
KNOWN_GUARDED_CLIENTS = {"bedrock-models", "google-models", "openai-tools"}

#: What an app imports to open an HTTP client the egress guard is inside, or to ask the guard
#: itself (rail 15).
_GUARDED_CLIENT_NAMES = frozenset({"http_client", "sync_http_client", "http_session", "RequestGuard"})

#: The apps that declare the reasoning-effort levels of the models they list, for rail 16: each
#: model app with a catalog of its own.
KNOWN_EFFORT_DECLARERS = {"anthropic-models", "bedrock-models", "openrouter-models"}

#: The keywords a model's levels are declared with (rail 16): a listed model's own, and the reader
#: ``register_branded_app`` takes them from a vendor's record with.
_EFFORT_KEYWORDS = frozenset({"efforts", "efforts_of"})

#: The apps that ask the SDK which models take adaptive thinking, for rail 17.
KNOWN_ADAPTIVE_ASKERS = {"bedrock-models"}

#: Each list's route, and the core feature that names it (rail 18).
LIST_FEATURES = {"/api/waiting": "waiting-list", "/api/running": "running-list"}

#: The apps that read the two lists, for rail 18.
KNOWN_LIST_READERS = {"menu-bar-companion"}


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    """The SDK resolves core's home when it loads. Not the real one."""
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path / "home"))


def _declared(bundle: Path) -> list:
    manifest = json.loads((bundle / "app.json").read_text(encoding="utf-8"))
    declared = manifest.get("requiresCoreFeatures", [])
    return declared if isinstance(declared, list) else [declared]


def _reads_the_answers(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes the approval brief from the SDK and reads its
    ``answers``: ``brief.get("answers")`` or ``brief["answers"]``."""
    imports = reads = False
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.channel":
                imports = imports or any(a.name == "approval_brief_for" for a in node.names)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                reads = reads or (
                    node.func.attr == "get"
                    and bool(node.args)
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "answers"
                )
            elif isinstance(node, ast.Subscript):
                key = node.slice
                reads = reads or (isinstance(key, ast.Constant) and key.value == "answers")
    return imports and reads


def test_every_declared_feature_is_one_the_installed_core_offers():
    from personalclaw.sdk.features import CORE_FEATURES

    unknown = {
        bundle.name: [f for f in _declared(bundle) if f not in CORE_FEATURES]
        for bundle in BUNDLES
    }
    unknown = {name: names for name, names in unknown.items() if names}
    assert unknown == {}, (
        f"these apps declare core features the installed PersonalClaw does not offer: {unknown} "
        f"(it offers {sorted(CORE_FEATURES)})"
    )


def test_every_app_that_offers_the_briefs_answers_declares_them():
    from personalclaw.sdk.features import APPROVAL_ANSWERS

    readers = {bundle.name for bundle in BUNDLES if _reads_the_answers(bundle)}
    assert KNOWN_READERS <= readers, (
        f"the scan no longer sees these apps read the brief's answers: "
        f"{sorted(KNOWN_READERS - readers)}"
    )
    undeclared = sorted(
        name for name in readers
        if APPROVAL_ANSWERS not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps offer the approval brief's answers without declaring "
        f"'requiresCoreFeatures': ['{APPROVAL_ANSWERS}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_a_reader_from_an_app_that_reads_nothing(tmp_path):
    """Positive and negative control, in the shape the rail reads."""
    reader = tmp_path / "reader-app"
    reader.mkdir()
    (reader / "app.json").write_text('{"name": "reader-app", "version": "0.1.0"}')
    (reader / "delivery.py").write_text(
        "from personalclaw.sdk.channel import approval_brief_for\n\n\n"
        "def answers(event):\n"
        "    return (approval_brief_for(event) or {}).get('answers') or []\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "provider.py").write_text("def answers(d):\n    return d.get('answers')\n")
    assert _reads_the_answers(reader) is True
    assert _reads_the_answers(other) is False


def _downloads_through_the_guard(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``open_url`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.net":
                if any(alias.name == "open_url" for alias in node.names):
                    return True
    return False


def test_every_app_that_downloads_through_the_guard_declares_it():
    from personalclaw.sdk.features import GUARDED_DOWNLOAD

    downloaders = {bundle.name for bundle in BUNDLES if _downloads_through_the_guard(bundle)}
    assert KNOWN_DOWNLOADERS <= downloaders, (
        f"the scan no longer sees these apps download with open_url: "
        f"{sorted(KNOWN_DOWNLOADERS - downloaders)}"
    )
    undeclared = sorted(
        name for name in downloaders if GUARDED_DOWNLOAD not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps download with personalclaw.sdk.net.open_url without declaring "
        f"'requiresCoreFeatures': ['{GUARDED_DOWNLOAD}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_a_downloader_from_an_app_that_only_fetches(tmp_path):
    """Positive and negative control for rail 3."""
    downloader = tmp_path / "downloader-app"
    downloader.mkdir()
    (downloader / "app.json").write_text('{"name": "downloader-app", "version": "0.1.0"}')
    (downloader / "provider.py").write_text(
        "from personalclaw.sdk.net import EgressBlocked, open_url\n", encoding="utf-8"
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "provider.py").write_text("from personalclaw.sdk.net import fetch\n")
    assert _downloads_through_the_guard(downloader) is True
    assert _downloads_through_the_guard(other) is False


def _keeps_the_chats_trust(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``answer_in_chat`` or ``chat_grant`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.channel":
                if any(alias.name in _CHAT_TRUST_NAMES for alias in node.names):
                    return True
    return False


def test_every_app_that_keeps_a_conversations_trust_in_its_chat_declares_it():
    from personalclaw.sdk.features import CHAT_TRUST

    trusters = {bundle.name for bundle in BUNDLES if _keeps_the_chats_trust(bundle)}
    assert KNOWN_CHAT_TRUSTERS <= trusters, (
        f"the scan no longer sees these apps give or read a chat's Trust: "
        f"{sorted(KNOWN_CHAT_TRUSTERS - trusters)}"
    )
    undeclared = sorted(name for name in trusters if CHAT_TRUST not in _declared(ROOT / name))
    assert undeclared == [], (
        f"these apps give or read a chat's Trust without declaring "
        f"'requiresCoreFeatures': ['{CHAT_TRUST}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_keeps_the_chats_trust_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 4."""
    truster = tmp_path / "truster-app"
    truster.mkdir()
    (truster / "app.json").write_text('{"name": "truster-app", "version": "0.1.0"}')
    (truster / "handler.py").write_text(
        "from personalclaw.sdk.channel import approval_brief_for, chat_grant\n", encoding="utf-8"
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "handler.py").write_text("from personalclaw.sdk.channel import approval_brief_for\n")
    assert _keeps_the_chats_trust(truster) is True
    assert _keeps_the_chats_trust(other) is False


def _links_on_its_channel(bundle: Path) -> bool:
    """Whether the bundle's shipped code links a chat naming the channel, or asks a link's channel:
    a ``link_channel`` call given ``provider``, a ``set_channel_link`` call given
    ``channel_provider``, or a ``get_channel_provider`` call."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            named = {kw.arg for kw in node.keywords}
            if (
                node.func.attr == "get_channel_provider"
                or (node.func.attr == "link_channel" and "provider" in named)
                or (node.func.attr == "set_channel_link" and "channel_provider" in named)
            ):
                return True
    return False


def test_every_app_that_links_a_chat_on_its_channel_declares_it():
    from personalclaw.sdk.features import LINKS_NAME_THEIR_CHANNEL

    linkers = {bundle.name for bundle in BUNDLES if _links_on_its_channel(bundle)}
    assert KNOWN_CHANNEL_LINKERS <= linkers, (
        f"the scan no longer sees these apps link a chat on their channel: "
        f"{sorted(KNOWN_CHANNEL_LINKERS - linkers)}"
    )
    undeclared = sorted(
        name for name in linkers if LINKS_NAME_THEIR_CHANNEL not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps link a chat on their channel without declaring "
        f"'requiresCoreFeatures': ['{LINKS_NAME_THEIR_CHANNEL}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_links_on_its_channel_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 5."""
    linker = tmp_path / "linker-app"
    linker.mkdir()
    (linker / "app.json").write_text('{"name": "linker-app", "version": "0.1.0"}')
    (linker / "interactions.py").write_text(
        "def resume(ds, chat, ts, channel):\n"
        "    ds.link_channel(chat, ts, channel, provider='linker')\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "handler.py").write_text(
        "def own(sessions, key, channel):\n    sessions.set_channel_link(key, key, channel)\n",
        encoding="utf-8",
    )
    assert _links_on_its_channel(linker) is True
    assert _links_on_its_channel(other) is False


def _calls(bundle: Path, name: str) -> list[tuple[str, ast.Call]]:
    """Every call of *name* in the bundle's shipped code, by the file it is in."""
    found = []
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if called == name:
                    found.append((f"{path.relative_to(bundle)}:{node.lineno}", node))
    return found


def _writes_turns(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``save_conversation_turn`` or ``arrived_on`` from
    the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.channel":
                if any(alias.name in _TURN_SOURCE_NAMES for alias in node.names):
                    return True
    return False


def test_every_app_that_saves_its_turns_declares_that_they_name_their_channel():
    from personalclaw.sdk.features import TURNS_NAME_THEIR_CHANNEL

    writers = {bundle.name for bundle in BUNDLES if _writes_turns(bundle)}
    assert KNOWN_TURN_WRITERS <= writers, (
        f"the scan no longer sees these apps save their turns: "
        f"{sorted(KNOWN_TURN_WRITERS - writers)}"
    )
    undeclared = sorted(
        name for name in writers if TURNS_NAME_THEIR_CHANNEL not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps save a conversation's turns without declaring "
        f"'requiresCoreFeatures': ['{TURNS_NAME_THEIR_CHANNEL}'] in app.json: {undeclared}"
    )


def test_every_turn_an_app_saves_names_its_sender_and_its_channel():
    nameless = [
        f"{bundle.name}/{where}"
        for bundle in BUNDLES
        for where, call in _calls(bundle, "save_conversation_turn")
        if not {"source_user", "source_channel"} <= {kw.arg for kw in call.keywords}
    ]
    assert nameless == [], (
        f"these turns are saved without their sender and channel, so memory reads them as "
        f"nobody's: {nameless}"
    )
    assert _calls(ROOT / "slack-channel", "save_conversation_turn"), "the scan sees no turn saved"


def test_the_scan_tells_a_turn_that_names_its_channel_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 6."""
    writer = tmp_path / "writer-app"
    writer.mkdir()
    (writer / "app.json").write_text('{"name": "writer-app", "version": "0.1.0"}')
    (writer / "handler.py").write_text(
        "from personalclaw.sdk.channel import save_conversation_turn\n\n\n"
        "def keep(log, key, text, reply, user):\n"
        "    save_conversation_turn(log, key, text, reply, source_thread=key, source_user=user,\n"
        "                           source_channel='writer')\n"
        "    save_conversation_turn(log, key, text, reply, source_thread=key)\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "handler.py").write_text("from personalclaw.sdk.channel import redact\n")
    assert _writes_turns(writer) is True
    assert _writes_turns(other) is False
    named = [
        {"source_user", "source_channel"} <= {kw.arg for kw in call.keywords}
        for _where, call in _calls(writer, "save_conversation_turn")
    ]
    assert named == [True, False]


def _offers_digest_replies(bundle: Path) -> bool:
    """Whether the bundle's shipped code offers a message to ``answer_channel_reply``."""
    return bool(_calls(bundle, "answer_channel_reply"))


def test_every_app_that_offers_its_messages_to_the_digests_answer_declares_it():
    from personalclaw.sdk.features import DIGEST_REPLIES

    answerers = {bundle.name for bundle in BUNDLES if _offers_digest_replies(bundle)}
    assert KNOWN_DIGEST_ANSWERERS <= answerers, (
        f"the scan no longer sees these apps offer a message to answer_channel_reply: "
        f"{sorted(KNOWN_DIGEST_ANSWERERS - answerers)}"
    )
    undeclared = sorted(
        name for name in answerers if DIGEST_REPLIES not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps offer a message to answer_channel_reply without declaring "
        f"'requiresCoreFeatures': ['{DIGEST_REPLIES}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_offers_the_digests_answer_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 7."""
    answerer = tmp_path / "answerer-app"
    answerer.mkdir()
    (answerer / "app.json").write_text('{"name": "answerer-app", "version": "0.1.0"}')
    (answerer / "handler.py").write_text(
        "async def on_dm(services, msg):\n"
        "    return await services.answer_channel_reply('answerer', msg, is_dm=True)\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "handler.py").write_text(
        "async def on_dm(services, msg):\n"
        "    return await services.deliver_channel_inbound('other', msg)\n",
        encoding="utf-8",
    )
    assert _offers_digest_replies(answerer) is True
    assert _offers_digest_replies(other) is False


def _screens_each_call(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``screen_tool_call`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.channel":
                if any(alias.name == "screen_tool_call" for alias in node.names):
                    return True
    return False


def test_every_app_that_screens_a_call_with_the_deny_list_declares_it():
    from personalclaw.sdk.features import TOOL_CALL_SCREEN

    screeners = {bundle.name for bundle in BUNDLES if _screens_each_call(bundle)}
    assert KNOWN_SCREENERS <= screeners, (
        f"the scan no longer sees these apps screen a call with the deny-list: "
        f"{sorted(KNOWN_SCREENERS - screeners)}"
    )
    undeclared = sorted(
        name for name in screeners if TOOL_CALL_SCREEN not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps screen a call with personalclaw.sdk.channel.screen_tool_call without "
        f"declaring 'requiresCoreFeatures': ['{TOOL_CALL_SCREEN}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_screens_a_call_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 8."""
    screener = tmp_path / "screener-app"
    screener.mkdir()
    (screener / "app.json").write_text('{"name": "screener-app", "version": "0.1.0"}')
    (screener / "handler.py").write_text(
        "from personalclaw.sdk.channel import chat_grant, screen_tool_call\n", encoding="utf-8"
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "handler.py").write_text("from personalclaw.sdk.channel import chat_grant\n")
    assert _screens_each_call(screener) is True
    assert _screens_each_call(other) is False


def _closes_its_streams(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``closing_stream`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.model":
                if any(alias.name == "closing_stream" for alias in node.names):
                    return True
    return False


def test_every_app_that_reads_a_stream_inside_closing_stream_declares_it():
    from personalclaw.sdk.features import CLOSING_STREAMS

    closers = {bundle.name for bundle in BUNDLES if _closes_its_streams(bundle)}
    assert KNOWN_STREAM_CLOSERS <= closers, (
        f"the scan no longer sees these apps read a stream inside closing_stream: "
        f"{sorted(KNOWN_STREAM_CLOSERS - closers)}"
    )
    undeclared = sorted(name for name in closers if CLOSING_STREAMS not in _declared(ROOT / name))
    assert undeclared == [], (
        f"these apps read a model's stream inside closing_stream without declaring "
        f"'requiresCoreFeatures': ['{CLOSING_STREAMS}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_closes_its_streams_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 9."""
    closer = tmp_path / "closer-app"
    closer.mkdir()
    (closer / "app.json").write_text('{"name": "closer-app", "version": "0.1.0"}')
    (closer / "provider.py").write_text(
        "async def review(provider, prompt):\n"
        "    from personalclaw.sdk.model import EVENT_TEXT_CHUNK, closing_stream\n\n"
        "    async with closing_stream(provider.stream(prompt)) as events:\n"
        "        return [e.text async for e in events if e.kind == EVENT_TEXT_CHUNK]\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "provider.py").write_text("from personalclaw.sdk.model import EVENT_TEXT_CHUNK\n")
    assert _closes_its_streams(closer) is True
    assert _closes_its_streams(other) is False


def _names_who_asked(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``turn_asked_by`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.channel":
                if any(alias.name == "turn_asked_by" for alias in node.names):
                    return True
    return False


def test_every_app_that_runs_its_turns_names_who_asked_for_each_and_declares_it():
    from personalclaw.sdk.features import TURNS_NAME_WHO_ASKED

    runners = {b.name for b in BUNDLES if _calls(b, "save_conversation_turn")}
    assert KNOWN_TURN_WRITERS <= runners, (
        f"the scan no longer sees these apps run their turns: {sorted(KNOWN_TURN_WRITERS - runners)}"
    )
    unnamed = sorted(name for name in runners if not _names_who_asked(ROOT / name))
    assert unnamed == [], (
        f"these apps run a conversation's turns without saying whose message each answers "
        f"(turn_asked_by), so the owner's memory takes what a colleague's turn asks for: {unnamed}"
    )
    undeclared = sorted(
        name for name in runners if TURNS_NAME_WHO_ASKED not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps name who asked for their turns without declaring "
        f"'requiresCoreFeatures': ['{TURNS_NAME_WHO_ASKED}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_names_who_asked_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 10."""
    runner = tmp_path / "runner-app"
    runner.mkdir()
    (runner / "app.json").write_text('{"name": "runner-app", "version": "0.1.0"}')
    (runner / "handler.py").write_text(
        "from personalclaw.sdk.channel import arrived_on, turn_asked_by\n", encoding="utf-8"
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "handler.py").write_text("from personalclaw.sdk.channel import arrived_on\n")
    assert _names_who_asked(runner) is True
    assert _names_who_asked(other) is False


def _claims_its_messages(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``claim_message`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.channel":
                if any(alias.name == "claim_message" for alias in node.names):
                    return True
    return False


def test_every_app_that_claims_its_messages_declares_it():
    from personalclaw.sdk.features import MESSAGES_RUN_ONCE

    claimers = {bundle.name for bundle in BUNDLES if _claims_its_messages(bundle)}
    assert KNOWN_CLAIMERS <= claimers, (
        f"the scan no longer sees these apps claim their messages: "
        f"{sorted(KNOWN_CLAIMERS - claimers)}"
    )
    undeclared = sorted(
        name for name in claimers if MESSAGES_RUN_ONCE not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps claim a message with personalclaw.sdk.channel.claim_message without "
        f"declaring 'requiresCoreFeatures': ['{MESSAGES_RUN_ONCE}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_claims_its_messages_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 11."""
    claimer = tmp_path / "claimer-app"
    claimer.mkdir()
    (claimer / "app.json").write_text('{"name": "claimer-app", "version": "0.1.0"}')
    (claimer / "transport.py").write_text(
        "from personalclaw.sdk.channel import ChannelMessage, claim_message\n", encoding="utf-8"
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "transport.py").write_text("from personalclaw.sdk.channel import ChannelMessage\n")
    assert _claims_its_messages(claimer) is True
    assert _claims_its_messages(other) is False


def _reads_to_the_answers_end(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``until_terminal`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.model":
                if any(alias.name == "until_terminal" for alias in node.names):
                    return True
    return False


def test_every_app_that_reads_its_wire_to_the_answers_end_declares_it():
    from personalclaw.sdk.features import CUT_OFF_ANSWERS

    readers = {bundle.name for bundle in BUNDLES if _reads_to_the_answers_end(bundle)}
    assert KNOWN_TERMINAL_READERS <= readers, (
        f"the scan no longer sees these apps read their wire through until_terminal: "
        f"{sorted(KNOWN_TERMINAL_READERS - readers)}"
    )
    undeclared = sorted(name for name in readers if CUT_OFF_ANSWERS not in _declared(ROOT / name))
    assert undeclared == [], (
        f"these apps read their provider's wire through until_terminal without declaring "
        f"'requiresCoreFeatures': ['{CUT_OFF_ANSWERS}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_reads_to_the_answers_end_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 12."""
    reader = tmp_path / "reader-app"
    reader.mkdir()
    (reader / "app.json").write_text('{"name": "reader-app", "version": "0.1.0"}')
    (reader / "provider.py").write_text(
        "from personalclaw.sdk.model import closing_stream, until_terminal\n", encoding="utf-8"
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "provider.py").write_text("from personalclaw.sdk.model import closing_stream\n")
    assert _reads_to_the_answers_end(reader) is True
    assert _reads_to_the_answers_end(other) is False


def _asks_the_hooks(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``ask_pre_tool_hooks`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.channel":
                if any(alias.name == "ask_pre_tool_hooks" for alias in node.names):
                    return True
    return False


def test_every_app_that_asks_the_blocking_hooks_declares_it():
    from personalclaw.sdk.features import PRE_TOOL_HOOKS

    askers = {bundle.name for bundle in BUNDLES if _asks_the_hooks(bundle)}
    assert KNOWN_HOOK_ASKERS <= askers, (
        f"the scan no longer sees these apps ask the blocking hooks: "
        f"{sorted(KNOWN_HOOK_ASKERS - askers)}"
    )
    undeclared = sorted(name for name in askers if PRE_TOOL_HOOKS not in _declared(ROOT / name))
    assert undeclared == [], (
        f"these apps ask personalclaw.sdk.channel.ask_pre_tool_hooks without declaring "
        f"'requiresCoreFeatures': ['{PRE_TOOL_HOOKS}'] in app.json: {undeclared}"
    )


def test_every_app_that_answers_its_own_turns_calls_asks_the_blocking_hooks():
    """An app that screens a call its own turn asks about decides that call itself, so the
    operator's blocking hooks are its to ask too: one that skips them approves what they refuse."""
    screeners = {bundle.name for bundle in BUNDLES if _screens_each_call(bundle)}
    askers = {bundle.name for bundle in BUNDLES if _asks_the_hooks(bundle)}
    assert screeners, "the scan sees no app that screens its own turn's calls: it reads nothing"
    assert sorted(screeners - askers) == [], (
        "these apps answer their own turns' calls without asking PersonalClaw's blocking hooks "
        "(personalclaw.sdk.channel.ask_pre_tool_hooks)"
    )


def test_the_scan_tells_an_app_that_asks_the_hooks_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 13."""
    asker = tmp_path / "asker-app"
    asker.mkdir()
    (asker / "app.json").write_text('{"name": "asker-app", "version": "0.1.0"}')
    (asker / "handler.py").write_text(
        "from personalclaw.sdk.channel import ask_pre_tool_hooks, screen_tool_call\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "handler.py").write_text("from personalclaw.sdk.channel import screen_tool_call\n")
    assert _asks_the_hooks(asker) is True
    assert _asks_the_hooks(other) is False


def _hands_over_an_instruction(bundle: Path) -> bool:
    """Whether the bundle's shipped code builds an ``IncomingMessage`` with an ``instruction``."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")
            if name == "IncomingMessage" and any(kw.arg == "instruction" for kw in node.keywords):
                return True
    return False


def test_every_app_that_hands_over_a_message_s_instruction_declares_it():
    from personalclaw.sdk.features import MESSAGE_INSTRUCTIONS

    carriers = {bundle.name for bundle in BUNDLES if _hands_over_an_instruction(bundle)}
    assert KNOWN_INSTRUCTION_CARRIERS <= carriers, (
        f"the scan no longer sees these apps hand over a message's instruction: "
        f"{sorted(KNOWN_INSTRUCTION_CARRIERS - carriers)}"
    )
    undeclared = sorted(
        name for name in carriers if MESSAGE_INSTRUCTIONS not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps hand PersonalClaw an IncomingMessage instruction without declaring "
        f"'requiresCoreFeatures': ['{MESSAGE_INSTRUCTIONS}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_hands_over_an_instruction_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 14."""
    carrier = tmp_path / "carrier-app"
    carrier.mkdir()
    (carrier / "app.json").write_text('{"name": "carrier-app", "version": "0.1.0"}')
    (carrier / "provider.py").write_text(
        "from personalclaw.sdk.inbox import IncomingMessage\n"
        "def row(text, prompt):\n"
        "    return IncomingMessage(id='1', channel_id='c', channel_name='c', text=text,\n"
        "                           instruction=prompt)\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "provider.py").write_text(
        "from personalclaw.sdk.inbox import IncomingMessage\n"
        "def row(text):\n"
        "    return IncomingMessage(id='1', channel_id='c', channel_name='c', text=text)\n",
        encoding="utf-8",
    )
    assert _hands_over_an_instruction(carrier) is True
    assert _hands_over_an_instruction(other) is False


def _opens_a_guarded_client(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes a guarded HTTP client from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.net":
                if any(alias.name in _GUARDED_CLIENT_NAMES for alias in node.names):
                    return True
    return False


def test_every_app_that_opens_a_guarded_client_declares_it():
    from personalclaw.sdk.features import GUARDED_CLIENTS

    openers = {bundle.name for bundle in BUNDLES if _opens_a_guarded_client(bundle)}
    assert KNOWN_GUARDED_CLIENTS <= openers, (
        f"the scan no longer sees these apps open a guarded client: "
        f"{sorted(KNOWN_GUARDED_CLIENTS - openers)}"
    )
    undeclared = sorted(
        name for name in openers if GUARDED_CLIENTS not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps open an HTTP client from personalclaw.sdk.net without declaring "
        f"'requiresCoreFeatures': ['{GUARDED_CLIENTS}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_opens_a_guarded_client_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 15."""
    opener = tmp_path / "opener-app"
    opener.mkdir()
    (opener / "app.json").write_text('{"name": "opener-app", "version": "0.1.0"}')
    (opener / "provider.py").write_text(
        "async def ask(url):\n"
        "    from personalclaw.sdk.net import http_session\n"
        "    async with http_session(model_provider=True) as session:\n"
        "        return await session.get(url)\n",
        encoding="utf-8",
    )
    other = tmp_path / "other-app"
    other.mkdir()
    (other / "app.json").write_text('{"name": "other-app", "version": "0.1.0"}')
    (other / "provider.py").write_text("from personalclaw.sdk.net import fetch\n")
    assert _opens_a_guarded_client(opener) is True
    assert _opens_a_guarded_client(other) is False


def _declares_its_models_levels(bundle: Path) -> bool:
    """Whether the bundle's shipped code declares its models' reasoning-effort levels: a call with
    an ``efforts`` or ``efforts_of`` keyword, a row with an ``efforts`` key, or ``wire_efforts``
    taken from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.model":
                if any(alias.name == "wire_efforts" for alias in node.names):
                    return True
            elif isinstance(node, ast.Call):
                if any(kw.arg in _EFFORT_KEYWORDS for kw in node.keywords):
                    return True
            elif isinstance(node, ast.Dict):
                if any(isinstance(k, ast.Constant) and k.value == "efforts" for k in node.keys):
                    return True
    return False


def test_every_app_that_declares_its_models_levels_declares_it():
    from personalclaw.sdk.features import MODEL_EFFORTS

    declarers = {bundle.name for bundle in BUNDLES if _declares_its_models_levels(bundle)}
    assert KNOWN_EFFORT_DECLARERS <= declarers, (
        f"the scan no longer sees these apps declare their models' levels: "
        f"{sorted(KNOWN_EFFORT_DECLARERS - declarers)}"
    )
    undeclared = sorted(
        name for name in declarers if MODEL_EFFORTS not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps declare their models' reasoning-effort levels without declaring "
        f"'requiresCoreFeatures': ['{MODEL_EFFORTS}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_declares_its_models_levels_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 16: one app for each way to declare levels, and one
    that lists its models with none of them."""
    sources = {
        "lister-app": (
            "from personalclaw.sdk.model import ModelInfo\n"
            "ROW = ModelInfo(id='m', name='m', efforts=['low', 'high'])\n"
        ),
        "brander-app": (
            "from personalclaw.sdk.model import register_branded_app\n"
            "def register(spec):\n"
            "    return register_branded_app(spec, efforts_of=lambda record: [])\n"
        ),
        "curator-app": "ROWS = ({'id': 'm', 'capabilities': ['chat'], 'efforts': []},)\n",
        "wire-app": "from personalclaw.sdk.model import ModelInfo, wire_efforts\n",
        "other-app": (
            "from personalclaw.sdk.model import ModelInfo\n"
            "ROW = ModelInfo(id='m', name='m', capabilities=['chat'])\n"
        ),
    }
    seen = {}
    for name, source in sources.items():
        app = tmp_path / name
        app.mkdir()
        (app / "app.json").write_text(f'{{"name": "{name}", "version": "0.1.0"}}')
        (app / "provider.py").write_text(source, encoding="utf-8")
        seen[name] = _declares_its_models_levels(app)
    assert seen == {
        "lister-app": True,
        "brander-app": True,
        "curator-app": True,
        "wire-app": True,
        "other-app": False,
    }


def _asks_which_models_think_adaptively(bundle: Path) -> bool:
    """Whether the bundle's shipped code takes ``thinks_adaptively`` from the SDK."""
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.sdk.model":
                if any(alias.name == "thinks_adaptively" for alias in node.names):
                    return True
    return False


def test_every_app_that_asks_which_models_think_adaptively_declares_it():
    from personalclaw.sdk.features import ADAPTIVE_THINKING

    askers = {bundle.name for bundle in BUNDLES if _asks_which_models_think_adaptively(bundle)}
    assert KNOWN_ADAPTIVE_ASKERS <= askers, (
        f"the scan no longer sees these apps ask which models think adaptively: "
        f"{sorted(KNOWN_ADAPTIVE_ASKERS - askers)}"
    )
    undeclared = sorted(
        name for name in askers if ADAPTIVE_THINKING not in _declared(ROOT / name)
    )
    assert undeclared == [], (
        f"these apps import thinks_adaptively without declaring "
        f"'requiresCoreFeatures': ['{ADAPTIVE_THINKING}'] in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_asks_which_models_think_adaptively_from_one_that_does_not(
    tmp_path,
):
    """Positive and negative control for rail 17."""
    sources = {
        "asker-app": "from personalclaw.sdk.model import thinks_adaptively, wire_efforts\n",
        "other-app": "from personalclaw.sdk.model import wire_efforts\n",
    }
    seen = {}
    for name, source in sources.items():
        app = tmp_path / name
        app.mkdir()
        (app / "app.json").write_text(f'{{"name": "{name}", "version": "0.1.0"}}')
        (app / "provider.py").write_text(source, encoding="utf-8")
        seen[name] = _asks_which_models_think_adaptively(app)
    assert seen == {"asker-app": True, "other-app": False}


def _lists_read(bundle: Path) -> set[str]:
    """The list routes the bundle reads: declared in its manifest's ``permissions.api``, or named
    in a string of its shipped code."""
    manifest = json.loads((bundle / "app.json").read_text(encoding="utf-8"))
    permissions = manifest.get("permissions")
    api = permissions.get("api", []) if isinstance(permissions, dict) else []
    read = {route for route in LIST_FEATURES if isinstance(api, list) and route in api}
    for path in sdk_contract.shipped_sources(bundle):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                read |= {route for route in LIST_FEATURES if route in node.value}
    return read


def test_every_app_that_reads_the_two_lists_declares_them():
    from personalclaw.sdk import features

    assert set(LIST_FEATURES.values()) <= features.CORE_FEATURES
    readers = {bundle.name: _lists_read(bundle) for bundle in BUNDLES}
    readers = {name: routes for name, routes in readers.items() if routes}
    assert KNOWN_LIST_READERS <= set(readers), (
        f"the scan no longer sees these apps read the lists: "
        f"{sorted(KNOWN_LIST_READERS - set(readers))}"
    )
    undeclared = {
        name: sorted(LIST_FEATURES[route] for route in routes) for name, routes in readers.items()
    }
    undeclared = {
        name: [f for f in needed if f not in _declared(ROOT / name)]
        for name, needed in undeclared.items()
    }
    undeclared = {name: missing for name, missing in undeclared.items() if missing}
    assert undeclared == {}, (
        f"these apps read the waiting or running list without declaring the core feature in "
        f"'requiresCoreFeatures' in app.json: {undeclared}"
    )


def test_the_scan_tells_an_app_that_reads_the_lists_from_one_that_does_not(tmp_path):
    """Positive and negative control for rail 18."""
    apps = {
        "declares-app": ({"api": ["/api/waiting", "/api/ws"]}, ""),
        "calls-app": ({"api": []}, 'ROUTE = "/api/running"\n'),
        "other-app": ({"api": ["/api/approvals"]}, 'ROUTE = "/api/approvals"\n'),
    }
    seen = {}
    for name, (permissions, source) in apps.items():
        app = tmp_path / name
        app.mkdir()
        manifest = {"name": name, "version": "0.1.0", "permissions": permissions}
        (app / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
        (app / "client.py").write_text(source, encoding="utf-8")
        seen[name] = _lists_read(app)
    assert seen == {
        "declares-app": {"/api/waiting"},
        "calls-app": {"/api/running"},
        "other-app": set(),
    }
