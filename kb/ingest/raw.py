"""What arrives from any origin (plan 3.2): a typed note, a pushed item, a connector's pull."""
from typing import Literal

from pydantic import Field

from kb.schema.models import ContentPointer, Model, PartialDate, Participant, Timestamp

MAX_TEXT = 50_000


class RawItem(Model):
    channel: str = Field("chat", min_length=1, max_length=40, description="chat, slack, email, zoom, calendar, …")
    text: str = Field(..., min_length=1, max_length=MAX_TEXT)
    received_at: Timestamp | None = Field(None, description="default: now")
    reference_time: PartialDate | None = Field(None, description="when the content is about, if known")
    external_id: str | None = Field(None, max_length=300, description="id in the origin system, for dedupe")
    context_ref: str | None = Field(None, max_length=300, description="thread / conversation id")
    author: Participant | None = None
    participants: list[Participant] = Field(default_factory=list, max_length=200)
    content_pointers: list[ContentPointer] = Field(default_factory=list)
    priority: Literal["high", "normal", "low"] = "normal"
    account: str | None = Field(None, max_length=300, description="the account it came through, "
                                "'<channel>:<account>' (email:glen@acme.com): decides its context (D-044)")
    context: str | None = Field(None, max_length=40, description="file it under this context instead "
                                "(a note about work typed by the owner)")
    labels: list[str] = Field(default_factory=list, max_length=50, description="email labels, for never-store rules "
                              "(D-059); not stored")
    channel_name: str | None = Field(None, max_length=200, description="the channel's name, for never-store rules "
                                     "(D-059); not stored")
