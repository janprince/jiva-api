"""
Live: online events as streams and sessions.

- An online session is an online (or hybrid) `content.Event`; there is no
  second calendar. `online_session` holds what makes it a session or a stream
  (kind, questions, host, who may watch, the in-app stream and its replay,
  chat settings). An online event without that row is a plain meeting that
  anyone may join by its link.
- A session either streams inside the app (`streams_in_app`, "JCF Live") or
  opens an outside meeting at the event's `online_url`.
- The stream's `playback_url`, the meeting's id and passcode and the replay
  file are handed out only by apps/live/services.py, and only to someone who
  may watch, inside the join window. Lists never carry them.
- Chat, reactions, viewers, saves and replay progress belong to the event;
  so do questions, their votes and attendance.
"""

from django.db import models
from django.db.models import Q

from apps.content.models import Campaign, Event, Visibility
from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships.models import Program
from apps.people.models import Person


class SessionKind(models.TextChoices):
    QA = "QA", "Questions and answers"
    MEETING = "MEETING", "Meeting"
    STUDY_CIRCLE = "STUDY_CIRCLE", "Study circle"


class PlaybackType(models.TextChoices):
    HLS = "HLS", "HLS"
    DASH = "DASH", "DASH"
    PROGRESSIVE = "PROGRESSIVE", "MP4 file"


class ReplayStatus(models.TextChoices):
    NONE = "NONE", "No replay"
    PROCESSING = "PROCESSING", "Being prepared"
    AVAILABLE = "AVAILABLE", "Available"


class OnlineSession(Model):
    Kind = SessionKind
    PlaybackType = PlaybackType
    ReplayStatus = ReplayStatus
    Visibility = Visibility

    event = models.OneToOneField(Event, on_delete=models.CASCADE, related_name="online")
    kind = models.CharField(max_length=12, choices=SessionKind.choices, default=SessionKind.MEETING)
    questions_enabled = models.BooleanField(default=False, help_text="Members may send questions for the host.")
    host_name = models.CharField(max_length=255, blank=True)
    host_role = models.CharField(max_length=255, blank=True)
    host_portrait = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                      help_text="An approved portrait. Without one the app shows initials.")
    language = models.CharField(max_length=10, default="en", help_text="ISO 639-1 code, e.g. en, tw.")
    category = models.CharField(max_length=80, blank=True, help_text="Groups streams in the app, e.g. Meditation.")
    visibility = models.CharField(max_length=15, choices=Visibility.choices, default=Visibility.PUBLIC,
                                  help_text="Who may join, watch, ask and chat.")
    visibility_program = models.ForeignKey(Program, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    rescheduled_note = models.CharField(max_length=255, blank=True, help_text="Shown when the time has moved.")

    # An outside meeting (Zoom, Meet, ...) at the event's online_url.
    platform_name = models.CharField(max_length=60, blank=True,
                                     help_text="Named when the link's address does not say (e.g. a custom domain).")
    meeting_id = models.CharField(max_length=100, blank=True, help_text="Given out with the link only.")
    meeting_passcode = models.CharField(max_length=100, blank=True, help_text="Given out with the link only.")
    recording_url = models.URLField(max_length=500, blank=True, help_text="An outside meeting's recording.")
    recording_duration_sec = models.PositiveIntegerField(null=True, blank=True)

    # Streaming in the app (JCF Live).
    streams_in_app = models.BooleanField(default=False)
    playback_url = models.URLField(max_length=500, blank=True,
                                   help_text="The live stream's HLS, DASH or MP4 address, from any provider.")
    playback_type = models.CharField(max_length=12, choices=PlaybackType.choices, default=PlaybackType.HLS)
    captions_url = models.URLField(max_length=500, blank=True, help_text="A WebVTT track.")
    dvr_enabled = models.BooleanField(default=False, help_text="Viewers may rewind within the live window.")
    low_latency = models.BooleanField(default=False)
    replay = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                               help_text="The recording, a video in our own storage.")
    replay_status = models.CharField(max_length=10, choices=ReplayStatus.choices, default=ReplayStatus.NONE)
    replay_published = models.BooleanField(default=True, help_text="Untick to keep a ready replay out of the app.")
    replay_available_until = models.DateTimeField(null=True, blank=True)
    replay_chapters = models.JSONField(default=list, blank=True,
                                       help_text='[{"at": seconds, "title": "..."}], in order.')
    chat_enabled = models.BooleanField(default=True)
    chat_visible_to_guests = models.BooleanField(default=True)
    slow_mode_seconds = models.PositiveSmallIntegerField(default=0)
    max_message_length = models.PositiveSmallIntegerField(default=300)
    viewer_count_visible = models.BooleanField(default=True)
    sharing_allowed = models.BooleanField(default=True)
    giving_enabled = models.BooleanField(default=False, help_text="Show Give on the player during the stream.")
    campaign = models.ForeignKey(Campaign, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                 help_text="What gifts during the stream support; empty for general giving.")

    class Meta:
        db_table = "online_session"
        constraints = [
            one_of("kind", SessionKind, table="online_session"),
            one_of("playback_type", PlaybackType, table="online_session"),
            one_of("replay_status", ReplayStatus, table="online_session"),
            one_of("visibility", Visibility, table="online_session"),
            models.CheckConstraint(
                condition=Q(visibility=Visibility.PROGRAM_MEMBERS, visibility_program__isnull=False)
                | (~Q(visibility=Visibility.PROGRAM_MEMBERS) & Q(visibility_program__isnull=True)),
                name="online_session_program_only_for_members",
            ),
        ]

    def __str__(self) -> str:
        return f"Online: {self.event.title}"


# --- Chat ---------------------------------------------------------------------------


class ChatRole(models.TextChoices):
    PARTICIPANT = "PARTICIPANT", "Participant"
    HOST = "HOST", "Host"
    MODERATOR = "MODERATOR", "Moderator"


class ChatMessage(Model):
    """Text is cleaned and rate-limited on the server; a hidden message keeps
    its place in the list but carries no text."""

    Role = ChatRole

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="chat_messages")
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    display_name = models.CharField(max_length=120)
    role = models.CharField(max_length=12, choices=ChatRole.choices, default=ChatRole.PARTICIPANT)
    text = models.TextField()
    pinned = models.BooleanField(default=False)
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "chat_message"
        constraints = [one_of("role", ChatRole, table="chat_message")]
        indexes = [models.Index(fields=["event", "id"], name="chat_message_by_event")]


class ChatReport(Model):
    """Someone flagged a message for the moderators; once per person."""

    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="reports")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "chat_report"
        constraints = [models.UniqueConstraint(fields=["message", "person"], name="chat_report_once")]


class ChatBlock(Model):
    """Someone hid another person's messages from their own view, everywhere."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    blocked = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "chat_block"
        constraints = [models.UniqueConstraint(fields=["person", "blocked"], name="chat_block_once")]


class ChatMute(Model):
    """A moderator stopped someone posting in one event's chat."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="+")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    until = models.DateTimeField(null=True, blank=True, help_text="Empty: for the rest of the event.")
    created_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "chat_mute"
        constraints = [models.UniqueConstraint(fields=["event", "person"], name="chat_mute_once")]


# --- Watching ---------------------------------------------------------------------------


class ReactionKind(models.TextChoices):
    APPRECIATE = "APPRECIATE", "Appreciation"
    THANKS = "THANKS", "Thank you"
    INSIGHT = "INSIGHT", "Insightful"


class StreamReaction(Model):
    """Counted, never shown as chat."""

    Kind = ReactionKind

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="+")
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    kind = models.CharField(max_length=12, choices=ReactionKind.choices)

    class Meta:
        db_table = "stream_reaction"
        constraints = [one_of("kind", ReactionKind, table="stream_reaction")]
        indexes = [models.Index(fields=["event", "kind"], name="stream_reaction_counts")]


class StreamViewer(Model):
    """A playing device's heartbeat, so viewers are counted without anyone
    being shown to anyone. Kept after the stream: "joined live"."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="+")
    key = models.CharField(max_length=64)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    last_seen_at = models.DateTimeField()
    left_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "stream_viewer"
        constraints = [models.UniqueConstraint(fields=["event", "key"], name="stream_viewer_once")]


class StreamSave(Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "stream_save"
        constraints = [models.UniqueConstraint(fields=["account", "event"], name="stream_save_once")]


class ReplayProgress(Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="+")
    position_sec = models.PositiveIntegerField(default=0)
    completed = models.BooleanField(default=False)

    class Meta:
        db_table = "replay_progress"
        constraints = [models.UniqueConstraint(fields=["account", "event"], name="replay_progress_once")]


# --- Questions and attendance -------------------------------------------------------------


class QuestionStatus(models.TextChoices):
    PENDING = "PENDING", "In review"
    APPROVED = "APPROVED", "In the queue"
    ANSWERED = "ANSWERED", "Answered"
    HIDDEN = "HIDDEN", "Not shown"


class QuestionTopic(models.TextChoices):
    MEDITATION = "MEDITATION", "Meditation"
    DAILY_LIFE = "DAILY_LIFE", "Daily life"
    PATH = "PATH", "The path"
    OTHER = "OTHER", "Other"


class HiddenReason(models.TextChoices):
    MERGED = "MERGED", "Merged with a similar question"
    NOT_REACHED = "NOT_REACHED", "Not reached in the time"
    OFF_TOPIC = "OFF_TOPIC", "Outside this session"
    OTHER = "OTHER", "Other"


QUESTION_MAX_LENGTH = 500


class SessionQuestion(Model):
    """Reviewed by staff before anyone else sees it. Anonymous hides the
    asker's name from other members, never from the hosts."""

    Status = QuestionStatus
    Topic = QuestionTopic
    HiddenReason = HiddenReason

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="questions")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    text = models.TextField(max_length=QUESTION_MAX_LENGTH)
    topic = models.CharField(max_length=12, choices=QuestionTopic.choices, blank=True)
    is_anonymous = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=QuestionStatus.choices, default=QuestionStatus.PENDING)
    approved_at = models.DateTimeField(null=True, blank=True)
    hidden_reason = models.CharField(max_length=12, choices=HiddenReason.choices, blank=True)
    hidden_note = models.CharField(max_length=255, blank=True, help_text="Shown to the asker with the reason.")
    merged_into = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    answering_now = models.BooleanField(default=False, help_text="Pinned above the queue while the host answers.")
    answered_at = models.DateTimeField(null=True, blank=True)
    answer_text = models.TextField(blank=True)
    answer_at_sec = models.PositiveIntegerField(null=True, blank=True,
                                                help_text="Where the answer starts in the recording (a chapter).")

    class Meta:
        db_table = "session_question"
        constraints = [
            one_of("status", QuestionStatus, table="session_question"),
            one_of("topic", QuestionTopic, table="session_question", blank=True),
            one_of("hidden_reason", HiddenReason, table="session_question", blank=True),
        ]
        indexes = [models.Index(fields=["event", "status"], name="session_question_by_status")]

    @property
    def is_shown(self) -> bool:
        return self.status in (QuestionStatus.APPROVED, QuestionStatus.ANSWERED)


class QuestionVote(Model):
    question = models.ForeignKey(SessionQuestion, on_delete=models.CASCADE, related_name="votes")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "question_vote"
        constraints = [models.UniqueConstraint(fields=["question", "person"], name="question_vote_once")]


class AttendanceFeedback(models.TextChoices):
    HELPFUL = "HELPFUL", "Helpful"
    VERY_HELPFUL = "VERY_HELPFUL", "Very helpful"
    HARD_TO_FOLLOW = "HARD_TO_FOLLOW", "Hard to follow"


class SessionAttendance(Model):
    """Who attended an outside meeting. The member says so themselves; the
    host's list, once marked, wins."""

    Feedback = AttendanceFeedback

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="+")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    opened_at = models.DateTimeField(null=True, blank=True, help_text="When the app handed them to the meeting.")
    returned_at = models.DateTimeField(null=True, blank=True)
    self_confirmed = models.BooleanField(null=True, blank=True)
    self_confirmed_at = models.DateTimeField(null=True, blank=True)
    host_marked = models.BooleanField(null=True, blank=True)
    host_marked_at = models.DateTimeField(null=True, blank=True)
    host_marked_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    feedback = models.CharField(max_length=16, choices=AttendanceFeedback.choices, blank=True)

    class Meta:
        db_table = "session_attendance"
        constraints = [
            one_of("feedback", AttendanceFeedback, table="session_attendance", blank=True),
            models.UniqueConstraint(fields=["event", "person"], name="session_attendance_once"),
        ]

    @property
    def attended(self) -> bool | None:
        return self.host_marked if self.host_marked is not None else self.self_confirmed

    @property
    def source(self) -> str:
        if self.host_marked is not None:
            return "HOST"
        return "SELF" if self.self_confirmed is not None else ""
