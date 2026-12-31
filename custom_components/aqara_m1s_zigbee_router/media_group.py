from __future__ import annotations

import asyncio
from array import array
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
import logging
import os
import shutil
import sys
import time
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.components.media_player.browse_media import async_process_play_media_url
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.restore_state import RestoreEntity

from .icy_metadata import watch_icy_metadata
from .audio_batch import next_batch_boundary
from .group_sync import (
    COHORT_ALIGNMENT_COOLDOWN_SECONDS,
    CohortAlignmentGate,
    ReceiverTimingGuard,
    decide_group_sync_recovery,
)

from .const import (
    CONF_ZIGBEE_ROLE,
    DATA_RADIO_PLAYERS,
    DOMAIN,
    media_group_signal,
    media_group_volume_signal,
)

_LOGGER = logging.getLogger(__name__)

from . import rt_group, rt_install
from homeassistant.helpers.storage import Store

GROUP_PORT = 12347
GROUP_FIFO = "/tmp/aqara_m1s_group_fifo"
GROUP_NC_PID = "/tmp/aqara_m1s_group_nc.pid"
GROUP_APLAY_PID = "/tmp/aqara_m1s_group_aplay.pid"
GROUP_OWNER = "/tmp/aqara_m1s_group_owner"

PCM_RATE = 32000
PCM_CHANNELS = 1
PCM_SAMPLE_BYTES = 4
# The M1S ALSA driver reports period_size=1120 at 32 kHz, i.e. 35 ms.
# Use exactly one ALSA period per transport chunk, matching the stable single player.
CHUNK_SECONDS = 0.035
CHUNK_BYTES = int(PCM_RATE * PCM_CHANNELS * PCM_SAMPLE_BYTES * CHUNK_SECONDS)
# Batch only TCP writes; the shared sample clock still advances every ALSA period.
GROUP_TRANSPORT_TARGET_MS = 105
GROUP_TRANSPORT_PERIOD_MS = int(CHUNK_SECONDS * 1000)
GROUP_TRANSPORT_BATCH_CHUNKS = (GROUP_TRANSPORT_TARGET_MS + GROUP_TRANSPORT_PERIOD_MS - 1) // GROUP_TRANSPORT_PERIOD_MS

# Shared group jitter-buffer policy.  FFmpeg decodes freely into one bounded
# HA-side queue; one common playout clock then feeds every receiver.  This is
# deliberately aligned with the stable individual player so short HA/network
# stalls refill from buffered PCM instead of starving aplay.
GROUP_JITTER_BUFFER_SECONDS = 4.00
GROUP_PREBUFFER_SECONDS = 2.50
GROUP_REBUFFER_RESUME_SECONDS = 2.00
GROUP_REMOTE_PREFILL_SECONDS = 1.40
GROUP_JITTER_BUFFER_CHUNKS = max(1, round(GROUP_JITTER_BUFFER_SECONDS / CHUNK_SECONDS))
# This is upstream of the common clock. Leave startup, clock recovery, RT2
# lookahead and the separate late-join history on their original thresholds.
RADIO_SOURCE_MAX_SECONDS = 15
RADIO_SOURCE_MAX_CHUNKS = int(RADIO_SOURCE_MAX_SECONDS / CHUNK_SECONDS)
RADIO_SOURCE_GROW_CHUNKS = round(1.0 / CHUNK_SECONDS)
GROUP_PREBUFFER_CHUNKS = max(1, round(GROUP_PREBUFFER_SECONDS / CHUNK_SECONDS))
GROUP_REBUFFER_RESUME_CHUNKS = max(1, round(GROUP_REBUFFER_RESUME_SECONDS / CHUNK_SECONDS))
GROUP_REMOTE_PREFILL_CHUNKS = max(1, round(GROUP_REMOTE_PREFILL_SECONDS / CHUNK_SECONDS))
GROUP_SOURCE_STALL_TIMEOUT = 5.0

# v0.21.12: the recent PCM history is also the one live fanout buffer for every
# group member.  Members keep only a sequence cursor into this shared buffer;
# there are no independent HA-side PCM queues that can drift apart.  A member
# that falls behind the shared history window is isolated without moving the
# common group position.
SHARED_FANOUT_SECONDS = 6.0  # released history for late joins, never a startup threshold
RT_FILL_EVERY = 8  # at most one extra 35 ms block per 280 ms
RT_SOURCE_RESERVE = round(1.0 / CHUNK_SECONDS)
GROUP_HARD_SYNC_LOSS_SECONDS = 1.0
SYNC_LEAD_SECONDS = GROUP_REMOTE_PREFILL_SECONDS
SYNC_LEAD_CHUNKS = GROUP_REMOTE_PREFILL_CHUNKS
JOIN_BOUNDARY_SECONDS = CHUNK_SECONDS
JOIN_BOUNDARY_CHUNKS = 1
INITIAL_PREROLL_SECONDS = 0.0
INITIAL_PREROLL_CHUNKS = 0
START_COHORT_GRACE_SECONDS = 1.0
START_FIRST_MEMBER_TIMEOUT = 3.0
STARTUP_COHORT_SETTLE_SECONDS = 2.0
STARTUP_RESTORE_MAX_WAIT_SECONDS = 30.0
PLAYOUT_START_MARGIN_SECONDS = 0.02
# Preserve the clock through ordinary stalls and catch up from the HA jitter
# buffer. Only abandon timing after the entire four-second window is exceeded.
PLAYOUT_REBASE_THRESHOLD_SECONDS = GROUP_JITTER_BUFFER_SECONDS
PLAYOUT_REBASE_MARGIN_SECONDS = 0.0
RECONCILE_SECONDS = 1.0
RETURN_STABILIZE_SECONDS = 1.0
MEMBER_RETRY_BASE_SECONDS = 1.5
MEMBER_RETRY_MAX_SECONDS = 15.0
PCM_HEALTH_CHECK_SECONDS = 2.0
PCM_STALL_TIMEOUT = 12.0
PCM_START_GRACE_SECONDS = 8.0
# Two consecutive drain budgets fit inside the four-second shared history.
# A confirmed slow receiver is quarantined without pausing healthy peers.
WRITER_DRAIN_TIMEOUT = 1.25
WRITER_HIGH_WATER_BYTES = CHUNK_BYTES * 16
WRITER_LOW_WATER_BYTES = CHUNK_BYTES * 8
SOCKET_SNDBUF_BYTES = CHUNK_BYTES * 16
GROUP_RECEIVER_HEALTH_INTERVAL_SECONDS = 5.0
GROUP_RECEIVER_STALE_DELAY_FRAMES = int(PCM_RATE * 0.20)
GROUP_RECEIVER_STALE_AVAIL_MULTIPLIER = 2
GROUP_RECEIVER_STALE_CONFIRMATIONS = 3
RADIO_BROWSER_API_BASE = "http://de1.api.radio-browser.info/json/stations"
RADIO_BROWSER_MEDIA_PREFIX = "media-source://radio_browser/"
WATCHDOG_RESTART_DELAY = 3.0
WATCHDOG_MAX_RESTARTS = 3
WATCHDOG_SLOW_RETRY_DELAY = 30.0
WATCHDOG_STABLE_SECONDS = 30.0
FULL_RESYNC_RETRY_SECONDS = MEMBER_RETRY_BASE_SECONDS  # compatibility attribute only
FULL_RESYNC_HARD_TIMEOUT = 20.0  # compatibility safety net; member faults never call it
MANUAL_RESET_NORMAL_STOP_TIMEOUT = 6.0
MANUAL_RESET_REMOTE_TIMEOUT = 3.0
GROUP_FFMPEG_TERMINATE_TIMEOUT = 2.0
GROUP_FFMPEG_KILL_TIMEOUT = 3.0
MEMBER_REMOTE_START_TIMEOUT = 2.5
MEMBER_REMOTE_STOP_TIMEOUT = 1.5
MEMBER_CONNECT_ATTEMPTS = 6
MEMBER_CONNECT_TIMEOUT = 0.40
MEMBER_CONNECT_RETRY_DELAY = 0.08
WRITER_CLOSE_TIMEOUT = 0.75
TASK_CANCEL_TIMEOUT = 1.0
PERIODIC_RECEIVER_RESYNC_ENABLED = True
PERIODIC_RECEIVER_RESYNC_SECONDS = GROUP_RECEIVER_HEALTH_INTERVAL_SECONDS
PERIODIC_RECEIVER_RESYNC_MIN_MEMBERS = 2
SOFT_RESYNC_DRIFT_THRESHOLD_FRAMES = int(PCM_RATE * 0.20)
SOFT_RESYNC_MIN_REFERENCE_MEMBERS = 3
MANUAL_GROUP_RESYNC_COOLDOWN_SECONDS = 20.0
MANUAL_GROUP_RESYNC_COHORT_SECONDS = 4.0
MEMBER_STABLE_RESET_SECONDS = 30.0
RECEIVER_TIMING_MAX_PROBE_SECONDS = 0.15

# v0.20.2 proved that per-member correction is not usable on these hubs.
# Keep the old diagnostic attributes readable, but never enable per-hub
# resampling, per-hub buffers, or automatic drift correction.
ADAPTIVE_SYNC_ENABLED = False
ADAPTIVE_SYNC_MIN_MEMBERS = 2
ADAPTIVE_SYNC_HEALTH_MAX_AGE_SECONDS = GROUP_RECEIVER_HEALTH_INTERVAL_SECONDS * 2.5
ADAPTIVE_SYNC_DELAY_EMA_ALPHA = 0.65
ADAPTIVE_SYNC_DEADBAND_FRAMES = int(PCM_RATE * 0.006)  # ~6 ms
ADAPTIVE_SYNC_KP = 0.045
ADAPTIVE_SYNC_KI = 0.0012
ADAPTIVE_SYNC_INTEGRAL_LIMIT = 2.5
ADAPTIVE_SYNC_INTEGRAL_GATE_FRAMES = int(PCM_RATE * 0.080)  # integrate only inside 80 ms
ADAPTIVE_SYNC_MAX_RATE_OFFSET = 0.008  # ±0.8%
ADAPTIVE_SYNC_RATE_SLEW_PER_UPDATE = 0.004  # max 0.4% change per health sample
ADAPTIVE_SYNC_RATE_BYPASS = 0.00002

# v0.21.10 diagnostic-only drift instrumentation. These values never alter
# PCM, receiver timing, member rate, buffering, or resync behavior. They only
# quantify how the ALSA delay evolves while the unchanged v0.21.8 group plays.
DRIFT_DIAGNOSTICS_ENABLED = False
DRIFT_DIAGNOSTICS_WARMUP_SECONDS = 20.0
DRIFT_DIAGNOSTICS_LOG_INTERVAL_SECONDS = 30.0
DRIFT_DIAGNOSTICS_HISTORY_SECONDS = 300.0
DRIFT_DIAGNOSTICS_MIN_SAMPLES = 4
DRIFT_DIAGNOSTICS_MAX_SAMPLES = 96
GAIN_RAMP_SECONDS = 0.04
GAIN_RAMP_SAMPLES = max(1, int(PCM_RATE * GAIN_RAMP_SECONDS))
FFMPEG_NICE_TARGET = -5
APLAY_NICE_TARGET = -3
APLAY_BUFFER_TIME_US = 2000000
APLAY_PERIOD_TIME_US = 35000

SILENCE_CHUNK = b"\x00" * CHUNK_BYTES

# The interactive M1S shell truncates input at about 1 KiB per line.
GROUP_STOP_COMMAND = rt_group.STOP + "\n" + (
    f"for f in {GROUP_NC_PID} {GROUP_APLAY_PID}; do "
    '[ -f "$f" ] && kill -9 "$(cat "$f")" 2>/dev/null; '
    "done; "
    f"for p in $(ps w | grep '[n]c -l -p {GROUP_PORT}' | awk '{{print $1}}'); do "
    'kill -9 "$p" 2>/dev/null; done; '
    f"for p in $(ps w | grep '[a]play .*{GROUP_FIFO}' | awk '{{print $1}}'); do "
    'kill -9 "$p" 2>/dev/null; done; '
    f"rm -f {GROUP_NC_PID} {GROUP_APLAY_PID} {GROUP_FIFO} {GROUP_OWNER}"
)

GROUP_START_COMMAND = (
    GROUP_STOP_COMMAND
    + f'\nrm -f {GROUP_FIFO}; mkfifo {GROUP_FIFO}; '
    + f'nc -l -p {GROUP_PORT} </dev/null > {GROUP_FIFO} '
      '2>/tmp/aqara_m1s_group_nc.log & '
    + f'echo $! > {GROUP_NC_PID}; '
    + f'ALSA_CONFIG_PATH=/data/m1s_audio_03714/alsa.conf aplay -t raw -f S32_LE -c 1 -r {PCM_RATE} '
      f'--buffer-time={APLAY_BUFFER_TIME_US} '
      f'--period-time={APLAY_PERIOD_TIME_US} '
      '-D m1s_media '
      f'{GROUP_FIFO} </dev/null '
      '>/tmp/aqara_m1s_group_aplay.log 2>&1 & '
    + f'echo $! > {GROUP_APLAY_PID}; '
    + f'renice {APLAY_NICE_TARGET} -p "$(cat {GROUP_APLAY_PID})" '
      '>/dev/null 2>&1 || true; '
    + f'echo group > {GROUP_OWNER}'
)


@dataclass
class GroupMember:
    entry_id: str
    name: str
    client: Any
    coordinator: Any
    selected: bool = True
    state: str = "waiting"
    writer: asyncio.StreamWriter | None = None
    rt_link: rt_group.Link | None = None
    rt_peer: str | None = None
    rt_install_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rt_install_error: str | None = None
    shared_cursor: int | None = None
    writer_task: asyncio.Task | None = None
    prepare_task: asyncio.Task | None = None
    join_at_sequence: int | None = None
    ready_for_fanout: bool = False
    aligned_since_monotonic: float | None = None
    last_error: str | None = None
    generation: int = 0
    consecutive_drain_timeouts: int = 0
    rt_buffer_deferrals: int = 0
    rt_last_recovery: dict | None = None
    receiver_health_task: asyncio.Task | None = None
    last_receiver_health: dict[str, Any] | None = None
    stale_health_samples: int = 0
    last_stale_reason: str | None = None
    last_health_probe_monotonic: float = 0.0
    last_prepare_attempt_monotonic: float = 0.0
    prepare_failures: int = 0
    next_prepare_monotonic: float = 0.0
    was_online: bool | None = None
    online_since_monotonic: float | None = None
    lag_since_monotonic: float | None = None
    lag_peak_chunks: int = 0
    detaching: bool = False
    individual_suspended: bool = False
    resume_individual: bool = False
    muted_in_group: bool = False
    local_audio: Any = None
    local_volume_revision: int = -1
    adaptive_rate: float = 1.0
    adaptive_target_rate: float = 1.0
    adaptive_delay_ema: float | None = None
    adaptive_error_frames: float | None = None
    adaptive_last_error_frames: float | None = None
    adaptive_integral: float = 0.0
    adaptive_last_update_monotonic: float = 0.0
    adaptive_health_monotonic: float = 0.0
    adaptive_resample_residual: float = 0.0
    adaptive_corrections: int = 0
    # v0.21.10 read-only drift diagnostics. Positive trend means the ALSA
    # queued-delay is growing; negative trend means it is shrinking.
    drift_started_monotonic: float | None = None
    drift_baseline_monotonic: float | None = None
    drift_baseline_frames: float | None = None
    drift_delta_ms: float | None = None
    drift_slope_frames_per_second: float | None = None
    drift_ms_per_minute: float | None = None
    drift_estimated_ppm: float | None = None
    drift_samples: deque[tuple[float, float]] = field(
        default_factory=lambda: deque(maxlen=DRIFT_DIAGNOSTICS_MAX_SAMPLES)
    )

    @property
    def diagnostic_name(self) -> str:
        return f"{self.name}@{self.client.host}"


class GroupSourceBuffer(asyncio.Queue[bytes]):
    """Single-producer PCM queue. Only real surplus can grow radio headroom."""

    def __init__(self, media_id: str | None, media_url: str | None) -> None:
        super().__init__(maxsize=RADIO_SOURCE_MAX_CHUNKS)
        self.limit_chunks = GROUP_JITTER_BUFFER_CHUNKS
        self.playing = False
        http = ("http://", "https://")
        online = bool(media_url and media_url.lower().startswith(http))
        self.direct_http = bool(online and media_id and media_id.lower().startswith(http))
        self.radio = bool(
            online and media_id and media_id.startswith(RADIO_BROWSER_MEDIA_PREFIX)
        )

    def full(self) -> bool:
        return self.qsize() >= self.limit_chunks

    def put_nowait(self, item: bytes) -> None:
        # Queue.put also calls put_nowait. Keep backpressure during startup
        # and for files/Cast. Never delay consumption to reach a new target.
        super().put_nowait(item)
        if self.playing and self.radio and self.full() and self.limit_chunks < self.maxsize:
            self.limit_chunks = min(
                self.maxsize, self.limit_chunks + RADIO_SOURCE_GROW_CHUNKS
            )


class AqaraM1SMediaGroupManager:
    """Own one HA-clocked PCM timeline and independent multi-room receivers."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.members: dict[str, GroupMember] = {}
        self.rt_store = Store(hass, 1, DOMAIN + ".group_receiver")
        self.rt_preferred = True
        self.rt_enabled = True
        self.rt_fallback = None
        self.rt_task = None
        self.rt_rejoins = 0
        self.rt_last_rejoin = None
        self.rt_finishing = False
        self.individual_intent: set[str] = set()
        self.sound_intent: set[str] = set()
        self.entity: AqaraM1SMediaGroup | None = None
        self.media_entity_added = False

        self.media_url: str | None = None
        self.media_id: str | None = None
        self.media_type: str = MediaType.MUSIC
        self.media_title: str | None = None  # Existing resolved station/source name.
        self.track_title: str | None = None
        self.track_artist: str | None = None
        self.icy_station: str | None = None
        self._source_queue: GroupSourceBuffer | None = None
        self.metadata_task: asyncio.Task | None = None
        self.volume = 0.05
        self.muted = False
        self.desired_playing = False

        self.ffmpeg: asyncio.subprocess.Process | None = None
        self.broadcast_task: asyncio.Task | None = None
        self.stderr_task: asyncio.Task | None = None
        self.reconcile_task: asyncio.Task | None = None
        self.watchdog_task: asyncio.Task | None = None
        self.stable_task: asyncio.Task | None = None
        self.health_task: asyncio.Task | None = None
        self.periodic_receiver_resync_task: asyncio.Task | None = None
        self.slow_retry_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._generation = 0
        self._intent_generation = 0
        self._stream_intent_generation = 0
        self._last_superseded_intent_generation: int | None = None
        self._sequence = 0
        self._rt_extra_chunks = 0
        self._transport_batch_origin = 0
        self._transport_released_sequence = 0
        self._stream_started_monotonic: float | None = None
        self._playout_epoch_monotonic: float | None = None
        self._rt_epoch_us: int | None = None
        self.rt_history_rejoins = 0
        self._clock_rebase_count = 0
        self._last_pcm_monotonic: float | None = None
        self._watchdog_attempts = 0
        self._last_failure: str | None = None
        self._full_resync_count = 0
        self._last_full_resync_reason: str | None = None
        self._receiver_resync_count = 0
        self._last_receiver_resync_monotonic: float | None = None
        self._last_receiver_resync_reason: str | None = None
        self._last_manual_resync_monotonic: float | None = None
        self._manual_resync_skipped_reason: str | None = None
        self._last_soft_resync_check_monotonic: float | None = None
        self._last_adaptive_sync_control_monotonic: float = 0.0
        self._last_drift_summary_monotonic: float = 0.0
        self._fanout_lock = asyncio.Lock()
        self._fanout_condition = asyncio.Condition(self._fanout_lock)
        self._pcm_history: deque[tuple[int, bytes]] = deque(
            maxlen=round(SHARED_FANOUT_SECONDS / CHUNK_SECONDS)
        )
        self._rebuffer_events = 0
        self._silence_fill_events = 0
        self._source_rebuffering = False
        self._applied_volume = self.volume
        self._applied_muted = self.muted
        self._local_volume_revision = 0
        self._gain_current = self._effective_gain()
        self._gain_target = self._gain_current
        self._gain_ramp_start = self._gain_current
        self._gain_ramp_remaining = 0
        self._ffmpeg_nice_applied = False
        self._shutting_down = False
        # v0.21.13 startup gate: restored group playback is allowed to begin only
        # after the configured hub cohort has finished loading and every currently
        # selected hub is online with its group receiver connected. Manual Play and
        # normal live add/remove keep the v0.21.12 behaviour.
        self._startup_restore_pending = False
        self._startup_restore_deadline_monotonic: float | None = None
        self._startup_restore_fallback_reason: str | None = None
        self._startup_restore_intent_generation: int | None = None
        self._membership_last_change_monotonic = time.monotonic()
        self._cohort_alignment = CohortAlignmentGate()
        self._receiver_timing_guard = ReceiverTimingGuard()
        self._cohort_realigning = False
        self._last_timing_samples: dict[str, float] = {}

    def register_member(self, entry_id: str, name: str, client: Any, coordinator: Any,
                        local_audio: Any = None) -> None:
        existing = self.members.get(entry_id)
        selected = existing.selected if existing else True
        muted_in_group = existing.muted_in_group if existing else False
        online = bool(coordinator.last_update_success)
        self.members[entry_id] = GroupMember(
            entry_id=entry_id,
            name=name,
            client=client,
            coordinator=coordinator,
            selected=selected,
            muted_in_group=muted_in_group,
            local_audio=local_audio,
            state="waiting" if selected else "excluded",
            was_online=online,
            online_since_monotonic=time.monotonic() if online else None,
        )
        if online and local_audio is not None and self.rt_preferred:
            self.hass.async_create_background_task(
                rt_install.prepare_new(self, self.members[entry_id]), f"m1s_rt2_install_{entry_id}"
            )
        self._membership_last_change_monotonic = time.monotonic()
        self._signal_update()

    async def unregister_member(self, entry_id: str) -> None:
        member = self.members.get(entry_id)
        await self._detach_member(
            entry_id,
            stop_remote=bool(member and member.writer is not None),
            new_state="unloaded",
        )
        self.members.pop(entry_id, None)
        self.individual_intent.discard(entry_id)
        self.sound_intent.discard(entry_id)
        self._membership_last_change_monotonic = time.monotonic()
        self._signal_update()

    def set_selected(self, entry_id: str, selected: bool) -> None:
        member = self.members.get(entry_id)
        if member is None:
            return
        if member.selected != selected:
            self._membership_last_change_monotonic = time.monotonic()
        member.selected = selected
        if not selected:
            member.state = "excluded"
        elif entry_id in self.sound_intent:
            member.state = "playing_sound"
        elif entry_id in self.individual_intent:
            member.state = "playing_individual"
        else:
            member.state = "waiting_for_sync"
            member.last_prepare_attempt_monotonic = 0.0
            member.prepare_failures = 0
            member.next_prepare_monotonic = 0.0
        self._signal_update()
        if self.desired_playing:
            self._ensure_reconcile_task()

    async def async_member_disabled(self, entry_id: str) -> None:
        member = self.members.get(entry_id)
        had_group_session = bool(member and member.writer is not None)
        self.set_selected(entry_id, False)
        await self._detach_member(
            entry_id, stop_remote=had_group_session, new_state="excluded"
        )
        if member is not None:
            await self._resume_individual_after_group(member)

    async def async_member_enabled(self, entry_id: str) -> None:
        member = self.members.get(entry_id)
        if member is not None:
            await self._suspend_individual_for_group(member)
        self.set_selected(entry_id, True)
        if self.desired_playing:
            self._ensure_reconcile_task()

    async def async_claim_individual(self, entry_id: str) -> None:
        """Give the individual player priority and remove only the group receiver."""
        member = self.members.get(entry_id)
        had_group_session = bool(
            member
            and (
                member.writer is not None
                or (self.desired_playing and member.state in ("playing_group", "waiting_for_sync"))
            )
        )
        self.individual_intent.add(entry_id)
        await self._detach_member(
            entry_id,
            stop_remote=had_group_session,
            new_state=("playing_sound" if entry_id in self.sound_intent else "playing_individual"),
        )
        self._signal_update()

    async def async_claim_sound(self, entry_id: str) -> bool:
        """Give an integration sound absolute priority on exactly one hub."""
        member = self.members.get(entry_id)
        had_group_session = bool(
            member
            and (
                member.writer is not None
                or (member.prepare_task is not None and not member.prepare_task.done())
                or member.detaching
                or (self.desired_playing and member.state in ("playing_group", "waiting_for_sync"))
            )
        )
        self.sound_intent.add(entry_id)
        await self._detach_member(
            entry_id,
            stop_remote=had_group_session,
            new_state="playing_sound",
        )
        self._signal_update()
        return had_group_session

    async def async_release_sound(self, entry_id: str) -> None:
        """Release a priority sound and let the previous owner resume/rejoin."""
        self.sound_intent.discard(entry_id)
        member = self.members.get(entry_id)
        if member is not None:
            if entry_id in self.individual_intent:
                member.state = "playing_individual"
            elif member.selected:
                member.state = "waiting_for_sync" if self.desired_playing else "idle"
                member.last_prepare_attempt_monotonic = 0.0
                member.prepare_failures = 0
                member.next_prepare_monotonic = 0.0
        self._signal_update()
        if self.desired_playing:
            self._ensure_reconcile_task()

    def member_is_sound(self, entry_id: str) -> bool:
        return entry_id in self.sound_intent

    def mark_individual_intent(self, entry_id: str, active: bool) -> None:
        if active:
            self.individual_intent.add(entry_id)
            member = self.members.get(entry_id)
            if member and member.writer is None and entry_id not in self.sound_intent:
                member.state = "playing_individual"
        else:
            self.individual_intent.discard(entry_id)
            member = self.members.get(entry_id)
            if member and member.selected:
                member.state = "playing_sound" if entry_id in self.sound_intent else "waiting_for_sync"
                member.last_prepare_attempt_monotonic = 0.0
                member.prepare_failures = 0
                member.next_prepare_monotonic = 0.0
        self._signal_update()
        if self.desired_playing:
            self._ensure_reconcile_task()

    async def async_release_individual(self, entry_id: str) -> None:
        self.mark_individual_intent(entry_id, False)

    def member_is_individual(self, entry_id: str) -> bool:
        return entry_id in self.individual_intent

    def _member_online(self, member: GroupMember) -> bool:
        return bool(member.coordinator.last_update_success)

    def _eligible(self, member: GroupMember) -> bool:
        return (
            member.selected
            and member.entry_id not in self.individual_intent
            and member.entry_id not in self.sound_intent
            and self._member_online(member)
        )

    def _startup_configured_member_count(self) -> int:
        """Count enabled audio routers, including entries whose role is not known yet."""
        try:
            return sum(
                1
                for entry in self.hass.config_entries.async_entries(DOMAIN)
                if getattr(entry, "disabled_by", None) is None
                and entry.data.get(CONF_ZIGBEE_ROLE) != "coordinator"
            )
        except Exception:
            return len(self.members)

    def _startup_membership_settled(self) -> bool:
        """True once enabled audio routers are registered and selection has settled."""
        expected = self._startup_configured_member_count()
        if expected and len(self.members) < expected:
            return False
        return (
            time.monotonic() - self._membership_last_change_monotonic
            >= STARTUP_COHORT_SETTLE_SECONDS
        )

    def _startup_selected_members(self) -> list[GroupMember]:
        return [member for member in self.members.values() if member.selected]

    def _startup_cohort_receivers_ready(self) -> bool:
        """Require every selected startup hub online with port-12347 connected."""
        selected = self._startup_selected_members()
        if not selected:
            return False
        selected_ids = {member.entry_id for member in selected}
        selected_ready = all(
            self._member_online(member)
            and member.writer is not None
            and not member.detaching
            for member in selected
        )
        no_extra_receiver = all(
            member.entry_id in selected_ids
            for member in self.active_members
        )
        return selected_ready and no_extra_receiver

    def next_media_intent(self, reason: str) -> int:
        """Issue one monotonically increasing token for the newest user request."""
        self._intent_generation += 1
        _LOGGER.debug(
            "M1S group media intent generation=%s reason=%s",
            self._intent_generation,
            reason,
        )
        return self._intent_generation

    def media_intent_is_current(self, generation: int | None) -> bool:
        return (
            generation is None
            or (
                generation == self._intent_generation
                and not self._shutting_down
            )
        )

    def _discard_superseded_media_intent(
        self, generation: int | None, action: str
    ) -> None:
        if generation is None:
            return
        self._last_superseded_intent_generation = generation
        _LOGGER.info(
            "M1S group discarded superseded media request action=%s "
            "request_generation=%s current_generation=%s policy=latest_request_wins",
            action,
            generation,
            self._intent_generation,
        )
        self._signal_update()

    def _startup_restore_timed_out(self) -> bool:
        return bool(
            self._startup_restore_pending
            and self._startup_restore_deadline_monotonic is not None
            and time.monotonic() >= self._startup_restore_deadline_monotonic
        )

    def arm_startup_restore(self) -> int:
        """Prevent any restored source from starting before the startup cohort is ready."""
        self._startup_restore_pending = True
        self._startup_restore_deadline_monotonic = (
            time.monotonic() + STARTUP_RESTORE_MAX_WAIT_SECONDS
        )
        self._startup_restore_fallback_reason = None
        self._startup_restore_intent_generation = self.next_media_intent(
            "startup_restore"
        )
        return self._startup_restore_intent_generation

    def _signal_update(self) -> None:
        async_dispatcher_send(self.hass, media_group_signal())

    def _radio_player(self, entry_id: str) -> Any | None:
        return (
            self.hass.data.get(DOMAIN, {})
            .get(DATA_RADIO_PLAYERS, {})
            .get(entry_id)
        )

    async def _suspend_individual_for_group(self, member: GroupMember) -> None:
        player = self._radio_player(member.entry_id)
        if player is None:
            return
        try:
            should_resume = await player.async_suspend_for_group()
        except Exception as err:
            _LOGGER.warning(
                "M1S group could not suspend individual member=%s: %s",
                member.diagnostic_name,
                err,
            )
            return
        member.individual_suspended = True
        member.resume_individual = bool(
            member.resume_individual or should_resume
        )
        self.individual_intent.discard(member.entry_id)
        self._signal_update()

    async def _resume_individual_after_group(self, member: GroupMember) -> None:
        if not member.individual_suspended:
            return
        should_resume = member.resume_individual
        member.individual_suspended = False
        member.resume_individual = False
        player = self._radio_player(member.entry_id)
        if player is None:
            return
        try:
            await player.async_resume_after_group(should_resume)
        except Exception as err:
            _LOGGER.warning(
                "M1S group could not resume individual member=%s: %s",
                member.diagnostic_name,
                err,
            )

    async def _resume_suspended_individuals(self) -> None:
        """Release every 12346 player after a complete group stop/reset."""
        await asyncio.gather(
            *(
                self._resume_individual_after_group(member)
                for member in self.members.values()
                if member.individual_suspended
            ),
            return_exceptions=True,
        )

    @property
    def active_members(self) -> list[GroupMember]:
        return [
            m for m in self.members.values()
            if m.writer is not None and not m.detaching
        ]

    @property
    def ready_members(self) -> list[GroupMember]:
        return [m for m in self.active_members if m.ready_for_fanout]

    @property
    def ffmpeg_running(self) -> bool:
        # A finite producer can exit while the HA queue and RT2 still own PCM.
        # Don't let the reconciler launch another source over the audible tail.
        return self.ffmpeg is not None and (
            self.ffmpeg.returncode is None or (
                self.rt_enabled and self.broadcast_task is not None
                and not self.broadcast_task.done()
            )
        )

    def group_state(self) -> MediaPlayerState:
        if not self.desired_playing:
            return MediaPlayerState.IDLE
        if self._source_rebuffering:
            return MediaPlayerState.BUFFERING
        if self.ffmpeg_running and self.ready_members:
            return MediaPlayerState.PLAYING
        return MediaPlayerState.BUFFERING

    def attributes(self) -> dict[str, Any]:
        by_state: dict[str, list[str]] = {}
        for member in self.members.values():
            by_state.setdefault(member.state, []).append(member.diagnostic_name)
        timestamp = None
        if self._stream_started_monotonic is not None:
            timestamp = round((self._sequence - self._rt_extra_chunks) * CHUNK_SECONDS, 3)
        return {
            "transport": "clocked_shared_pcm_timeline",
            "group_receiver": "rt2" if self.rt_enabled else "legacy",
            "group_receiver_preferred": "rt2" if self.rt_preferred else "legacy",
            "single_receiver_rejoins": self.rt_rejoins,
            "rt2_history_rejoins": self.rt_history_rejoins,
            "last_single_rejoin": self.rt_last_rejoin,
            "rt_install_errors": {m.client.host:m.rt_install_error for m in self.members.values() if m.rt_install_error},
            "group_receiver_fallback": self.rt_fallback,
            "group_offset_ms": {m.client.host: m.rt_link.delta for m in self.ready_members if m.rt_link},
            "rt2_buffer_capacity_ms": rt_group.BUFFER_MS if self.rt_enabled else None,
            "rt2_buffer_ms": {
                m.client.host: (m.rt_link.buffer_ms
                                if rt_group.now() - m.rt_link.buffer_at < 12_000_000 else None)
                for m in self.ready_members if m.rt_link
            },
            "rt2_extra_sent_ms": self._rt_extra_chunks * GROUP_TRANSPORT_PERIOD_MS,
            "rt2_remaining_ms": {
                m.client.host: m.rt_link.remaining_ms()
                for m in self.ready_members if m.rt_link
            },
            "rt2_sample_age_ms": {
                m.client.host: m.rt_link.confirmed_age_ms()
                for m in self.ready_members if m.rt_link
            },
            "rt2_last_recovery": {
                m.client.host: m.rt_last_recovery for m in self.members.values()
                if m.rt_last_recovery is not None
            },
            "rt2_buffer_deferrals": {
                m.client.host: m.rt_buffer_deferrals for m in self.members.values()
                if m.rt_buffer_deferrals
            },
            "architecture": "google_home_style_coordinator_independent_receivers",
            "stream_sequence": self._sequence,
            "tcp_batch_periods": GROUP_TRANSPORT_BATCH_CHUNKS,
            "tcp_batch_ms": GROUP_TRANSPORT_TARGET_MS,
            "tcp_batch_min_ms": (GROUP_TRANSPORT_TARGET_MS // GROUP_TRANSPORT_PERIOD_MS) * GROUP_TRANSPORT_PERIOD_MS,
            "tcp_batch_max_ms": GROUP_TRANSPORT_BATCH_CHUNKS * GROUP_TRANSPORT_PERIOD_MS,
            "tcp_batch_bytes": GROUP_TRANSPORT_BATCH_CHUNKS * CHUNK_BYTES,
            "tcp_batch_pending_periods": max(0, self._sequence - self._transport_released_sequence),
            "stream_timestamp_seconds": timestamp,
            "sync_lead_seconds": self._prefill_target() * CHUNK_SECONDS,
            "initial_preroll_seconds": INITIAL_PREROLL_SECONDS,
            "join_boundary_seconds": JOIN_BOUNDARY_SECONDS,
            "group_jitter_buffer_seconds": (
                RADIO_SOURCE_MAX_SECONDS
                if self._source_queue is not None and self._source_queue.radio
                else GROUP_JITTER_BUFFER_SECONDS
            ),
            "source_buffer_ms": (
                self._source_queue.qsize() * GROUP_TRANSPORT_PERIOD_MS
                if self._source_queue is not None else 0
            ),
            "source_buffer_limit_ms": (
                self._source_queue.limit_chunks * GROUP_TRANSPORT_PERIOD_MS
                if self._source_queue is not None else 0
            ),
            "group_prebuffer_seconds": GROUP_PREBUFFER_SECONDS,
            "group_rebuffer_resume_seconds": GROUP_REBUFFER_RESUME_SECONDS,
            "group_remote_prefill_seconds": self._prefill_target() * CHUNK_SECONDS,
            "hard_sync_loss_threshold_ms": int(
                GROUP_HARD_SYNC_LOSS_SECONDS * 1000
            ),
            "rebuffer_events": self._rebuffer_events,
            "source_rebuffering": self._source_rebuffering,
            "silence_fill_events": self._silence_fill_events,
            "playout_clock_rebases": self._clock_rebase_count,
            "media_request_policy": "latest_request_wins",
            "media_intent_generation": self._intent_generation,
            "last_superseded_intent_generation": (
                self._last_superseded_intent_generation
            ),
            "selected_hubs": sorted(m.diagnostic_name for m in self.members.values() if m.selected),
            "active_hubs": sorted(m.diagnostic_name for m in self.active_members),
            "ready_hubs": sorted(m.diagnostic_name for m in self.ready_members),
            "waiting_for_sync": sorted(by_state.get("waiting_for_sync", [])),
            "join_at_timestamp_seconds": {
                member.diagnostic_name: round(member.join_at_sequence * CHUNK_SECONDS, 3)
                for member in self.members.values()
                if member.join_at_sequence is not None
            },
            "offline_hubs": sorted(by_state.get("offline", [])),
            "individual_hubs": sorted(by_state.get("playing_individual", [])),
            "priority_sound_hubs": sorted(by_state.get("playing_sound", [])),
            "excluded_hubs": sorted(by_state.get("excluded", [])),
            "last_failure": self._last_failure,
            "watchdog_restart_attempts": self._watchdog_attempts,
            "rejoin_sync_mode": "single_receiver" if self.rt_enabled else "coalesced_common_receiver_prefill",
            "automatic_legacy_fallback": False,
            "full_resync_count": self._full_resync_count,
            "last_full_resync_reason": self._last_full_resync_reason,
            "full_resync_retry_seconds": FULL_RESYNC_RETRY_SECONDS,
            "receiver_drift_guard_mode": (
                "confirmed_hard_fault_quarantines_affected_member_only"
            ),
            "receiver_soft_resync_threshold_ms": int(
                SOFT_RESYNC_DRIFT_THRESHOLD_FRAMES * 1000 / PCM_RATE
            ),
            "receiver_resync_interval_seconds": PERIODIC_RECEIVER_RESYNC_SECONDS,
            "automatic_cohort_rebuild_enabled": not self.rt_enabled,
            "automatic_cohort_cooldown_seconds": COHORT_ALIGNMENT_COOLDOWN_SECONDS,
            "cohort_alignment_pending": self._cohort_alignment.reason,
            "cohort_realigning": self._cohort_realigning,
            "receiver_timing_guard_mode": "relative_alsa_queue_proxy_not_acoustic_measurement",
            "receiver_timing_change_spread_ms": self._receiver_timing_guard.spread_ms,
            "receiver_timing_confirmations": self._receiver_timing_guard.confirmations,
            "member_diagnostics_by_entry_id": {
                member.entry_id: {
                    "name": member.name,
                    "host": member.client.host,
                    "state": member.state,
                    "ready_for_fanout": member.ready_for_fanout,
                    "prepare_failures": member.prepare_failures,
                    "last_error": member.last_error,
                    "receiver_health": member.last_receiver_health,
                    "shared_lag_ms": (
                        None if member.shared_cursor is None else
                        round(max(0, self._sequence - member.shared_cursor) * CHUNK_SECONDS * 1000)
                    ),
                }
                for member in self.members.values()
            },
            "manual_resync_cooldown_seconds": MANUAL_GROUP_RESYNC_COOLDOWN_SECONDS,
            "manual_resync_cohort_seconds": MANUAL_GROUP_RESYNC_COHORT_SECONDS,
            "last_manual_resync_age_seconds": (
                None
                if self._last_manual_resync_monotonic is None
                else round(time.monotonic() - self._last_manual_resync_monotonic, 1)
            ),
            "manual_resync_skipped_reason": self._manual_resync_skipped_reason,
            "adaptive_sync_enabled": ADAPTIVE_SYNC_ENABLED,
            "adaptive_sync_deadband_ms": round(
                ADAPTIVE_SYNC_DEADBAND_FRAMES * 1000 / PCM_RATE, 1
            ),
            "adaptive_sync_max_rate_percent": round(
                ADAPTIVE_SYNC_MAX_RATE_OFFSET * 100, 3
            ),
            "adaptive_member_rate": {
                member.diagnostic_name: round(member.adaptive_rate, 6)
                for member in self.ready_members
            },
            "adaptive_member_error_ms": {
                member.diagnostic_name: (
                    None
                    if member.adaptive_error_frames is None
                    else round(member.adaptive_error_frames * 1000 / PCM_RATE, 2)
                )
                for member in self.ready_members
            },
            "adaptive_member_corrections": {
                member.diagnostic_name: member.adaptive_corrections
                for member in self.ready_members
            },
            "startup_restore_pending": self._startup_restore_pending,
            "startup_restore_max_wait_seconds": STARTUP_RESTORE_MAX_WAIT_SECONDS,
            "startup_restore_remaining_seconds": (
                None
                if self._startup_restore_deadline_monotonic is None
                else round(
                    max(
                        0.0,
                        self._startup_restore_deadline_monotonic
                        - time.monotonic(),
                    ),
                    1,
                )
            ),
            "startup_restore_fallback_reason": (
                self._startup_restore_fallback_reason
            ),
            "startup_membership_settled": self._startup_membership_settled(),
            "startup_selected_receiver_count": sum(
                1 for member in self._startup_selected_members() if member.writer is not None
            ),
            "startup_selected_member_count": len(self._startup_selected_members()),
            "drift_diagnostics_enabled": DRIFT_DIAGNOSTICS_ENABLED,
            "drift_diagnostics_mode": "read_only_no_audio_correction",
            "drift_diagnostics_warmup_seconds": DRIFT_DIAGNOSTICS_WARMUP_SECONDS,
            "drift_diagnostics_log_interval_seconds": DRIFT_DIAGNOSTICS_LOG_INTERVAL_SECONDS,
            "drift_diagnostics_history_seconds": DRIFT_DIAGNOSTICS_HISTORY_SECONDS,
            "drift_member_delay_ms": {
                member.diagnostic_name: (
                    None
                    if not member.last_receiver_health
                    or not isinstance(member.last_receiver_health.get("alsa_delay_frames"), int)
                    else round(
                        member.last_receiver_health["alsa_delay_frames"] * 1000 / PCM_RATE, 3
                    )
                )
                for member in self.ready_members
            },
            "drift_member_delta_from_baseline_ms": {
                member.diagnostic_name: (
                    None if member.drift_delta_ms is None else round(member.drift_delta_ms, 3)
                )
                for member in self.ready_members
            },
            "drift_member_trend_ms_per_minute": {
                member.diagnostic_name: (
                    None
                    if member.drift_ms_per_minute is None
                    else round(member.drift_ms_per_minute, 4)
                )
                for member in self.ready_members
            },
            "drift_member_estimated_ppm": {
                member.diagnostic_name: (
                    None
                    if member.drift_estimated_ppm is None
                    else round(member.drift_estimated_ppm, 2)
                )
                for member in self.ready_members
            },
            "drift_member_samples": {
                member.diagnostic_name: len(member.drift_samples)
                for member in self.ready_members
            },
            "drift_latest_alsa_delay_spread_ms": self._latest_drift_spread_ms(),
            "receiver_resync_count": self._receiver_resync_count,
            "last_receiver_resync_reason": self._last_receiver_resync_reason,
            "last_receiver_resync_age_seconds": (
                None
                if self._last_receiver_resync_monotonic is None
                else round(time.monotonic() - self._last_receiver_resync_monotonic, 1)
            ),
            "return_stabilize_seconds": RETURN_STABILIZE_SECONDS,
            "pcm_health_check_seconds": PCM_HEALTH_CHECK_SECONDS,
            "pcm_stall_timeout_seconds": PCM_STALL_TIMEOUT,
            "pcm_age_seconds": (
                round(time.monotonic() - self._last_pcm_monotonic, 3)
                if self._last_pcm_monotonic is not None
                else None
            ),
            "member_retry_backoff_seconds": {
                member.diagnostic_name: (
                    0.0
                    if member.next_prepare_monotonic <= time.monotonic()
                    else round(member.next_prepare_monotonic - time.monotonic(), 1)
                )
                for member in self.members.values()
                if member.writer is None and member.selected
            },
            "member_prepare_failures": {
                member.diagnostic_name: member.prepare_failures
                for member in self.members.values()
                if member.prepare_failures > 0
            },
            "quarantined_hubs": sorted(
                member.diagnostic_name
                for member in self.members.values()
                if self.desired_playing
                and member.selected
                and member.writer is None
                and member.last_error is not None
            ),
            "member_last_error": {
                member.diagnostic_name: member.last_error
                for member in self.members.values()
                if member.last_error is not None
            },
            "shared_fanout_buffer_depth_ms": int(
                len(self._pcm_history) * CHUNK_SECONDS * 1000
            ),
            "shared_fanout_oldest_sequence": (
                self._pcm_history[0][0] if self._pcm_history else None
            ),
            "shared_fanout_newest_sequence": (
                self._pcm_history[-1][0] if self._pcm_history else None
            ),
            "member_shared_lag_ms": {
                member.diagnostic_name: int(
                    max(0, self._sequence - member.shared_cursor)
                    * CHUNK_SECONDS
                    * 1000
                )
                for member in self.active_members
                if member.shared_cursor is not None
            },
            "member_lag_age_seconds": {
                member.diagnostic_name: round(time.monotonic() - member.lag_since_monotonic, 3)
                for member in self.active_members
                if member.lag_since_monotonic is not None
            },
            "muted_hubs": sorted(
                member.diagnostic_name for member in self.members.values() if member.muted_in_group
            ),
            "sync_policy": "single_shared_fanout_buffer_common_sequence_no_adaptive",
            "queue_overflow_policy": (
                "quarantine_only_slow_member_keep_healthy_group_live"
            ),
            "receiver_health_interval_seconds": GROUP_RECEIVER_HEALTH_INTERVAL_SECONDS,
            "receiver_stale_confirmations_required": (
                GROUP_RECEIVER_STALE_CONFIRMATIONS
            ),
            "member_stale_health_samples": {
                member.diagnostic_name: member.stale_health_samples
                for member in self.active_members
            },
            "member_receiver_health": {
                member.diagnostic_name: member.last_receiver_health
                for member in self.active_members
                if member.last_receiver_health is not None
            },
            "writer_high_water_ms": int(WRITER_HIGH_WATER_BYTES / (PCM_RATE * PCM_CHANNELS * PCM_SAMPLE_BYTES) * 1000),
            "writer_drain_timeout_seconds": WRITER_DRAIN_TIMEOUT,
            "periodic_receiver_resync_enabled": PERIODIC_RECEIVER_RESYNC_ENABLED,
            "volume_apply_mode": "hub_alsa_softvol",
            "volume_transport_scaling": False,
            "volume_stream_restart": False,
            "volume_apply_pending": any(
                getattr(member.local_audio, "apply_pending", False) for member in self.active_members),
            "member_local_volume_levels": {
                member.diagnostic_name: getattr(member.local_audio, "applied_level", None)
                for member in self.members.values()},
            "member_local_volume_errors": {
                member.diagnostic_name: getattr(member.local_audio, "last_error", None)
                for member in self.members.values()
                if getattr(member.local_audio, "last_error", None)},
            "applied_volume_level": self._applied_volume,
            "applied_is_volume_muted": self._applied_muted,
            "volume_step_percent": 0.01,
            "gain_ramp_ms": 35,
            "ffmpeg_nice_target": FFMPEG_NICE_TARGET,
            "ffmpeg_nice_applied": self._ffmpeg_nice_applied,
            "aplay_nice_target": APLAY_NICE_TARGET,
            "aplay_buffer_ms": int(APLAY_BUFFER_TIME_US / 1000),
            "aplay_period_ms": int(APLAY_PERIOD_TIME_US / 1000),
        }

    def _clear_track_metadata(self) -> None:
        self.track_title = None
        self.track_artist = None
        self.icy_station = None

    def update_external_metadata(
        self,
        expected_media_id: str,
        title: Any,
        artist: Any,
        channel: Any,
    ) -> bool:
        """Update attributes only when the caller still owns the active stream."""
        if not self.desired_playing or expected_media_id not in (
            self.media_id,
            self.media_url,
        ):
            return False
        clean = lambda value: value.strip() if isinstance(value, str) and value.strip() else None
        values = (clean(title), clean(artist), clean(channel))
        channel_changed = values[2] is not None and self.media_title != values[2]
        if values != (self.track_title, self.track_artist, self.icy_station) or channel_changed:
            self.track_title, self.track_artist, self.icy_station = values
            if values[2] is not None:
                self.media_title = values[2]
            self._signal_update()
        return True

    def _start_metadata(self, generation: int) -> None:
        if not self.media_url or urlsplit(self.media_url).scheme.lower() not in ("http", "https"):
            return

        def update(title: str | None, artist: str | None, station: str | None) -> None:
            if generation != self._generation or not self.desired_playing or self._shutting_down:
                return
            # Only the existing ICY reader can promote a direct HTTP stream.
            # It excludes Cast before opening a connection. Generic media
            # titles or external metadata are not evidence of radio.
            queue = self._source_queue
            if queue is not None and queue.direct_http and (station or title):
                queue.radio = True
            values = (title, artist, station)
            if values != (self.track_title, self.track_artist, self.icy_station):
                self.track_title, self.track_artist, self.icy_station = values
                self._signal_update()

        self.metadata_task = self.hass.async_create_background_task(
            watch_icy_metadata(async_get_clientsession(self.hass), self.media_url, update),
            "aqara_m1s_group_icy_metadata",
        )

    async def async_start(
        self,
        media_url: str,
        media_id: str,
        media_type: str,
        title: str | None,
        *,
        intent_generation: int | None = None,
    ) -> None:
        if not self.media_intent_is_current(intent_generation):
            self._discard_superseded_media_intent(intent_generation, "play_start")
            return
        async with self._lock:
            if not self.media_intent_is_current(intent_generation):
                self._discard_superseded_media_intent(
                    intent_generation, "play_start_locked"
                )
                return
            self.media_url = media_url
            self.media_id = media_id
            self.media_type = media_type or MediaType.MUSIC
            self._clear_track_metadata()
            self.media_title = title
            self.desired_playing = True
            self._startup_restore_pending = False
            self._startup_restore_deadline_monotonic = None
            self._startup_restore_fallback_reason = None
            self._startup_restore_intent_generation = None
            self._watchdog_attempts = 0
            await self._restart_stream_locked(reason="user_play")
        self._ensure_reconcile_task()
        self._ensure_periodic_receiver_resync_task()
        self._signal_update()

    async def async_resume(
        self, *, intent_generation: int | None = None
    ) -> None:
        if not self.media_intent_is_current(intent_generation):
            self._discard_superseded_media_intent(intent_generation, "resume")
            return
        if not self.media_url:
            return
        async with self._lock:
            if not self.media_intent_is_current(intent_generation):
                self._discard_superseded_media_intent(
                    intent_generation, "resume_locked"
                )
                return
            self.desired_playing = True
            self._startup_restore_pending = False
            self._startup_restore_deadline_monotonic = None
            self._startup_restore_fallback_reason = None
            self._startup_restore_intent_generation = None
            if not self.ffmpeg_running:
                await self._restart_stream_locked(reason="resume")
            else:
                self._stream_intent_generation = self._intent_generation
        self._ensure_reconcile_task()
        self._ensure_periodic_receiver_resync_task()
        self._signal_update()

    async def async_resume_after_startup(
        self, *, intent_generation: int | None = None
    ) -> None:
        """Restore group playback only after the complete selected cohort is ready.

        This gate is used only for HA startup/reload restoration. It deliberately
        does not change manual Play or live member add/remove behaviour. Each
        selected hub is prepared with the normal GROUP_START_COMMAND first; FFmpeg
        and the common prefill start only when all selected receivers are connected.
        """
        if not self.media_intent_is_current(intent_generation):
            self._discard_superseded_media_intent(
                intent_generation, "startup_resume"
            )
            return
        if not self.media_url:
            return
        self.desired_playing = True
        self._startup_restore_pending = True
        if self._startup_restore_deadline_monotonic is None:
            self._startup_restore_deadline_monotonic = (
                time.monotonic() + STARTUP_RESTORE_MAX_WAIT_SECONDS
            )
        self._watchdog_attempts = 0
        await asyncio.gather(
            *(
                self._suspend_individual_for_group(member)
                for member in self._startup_selected_members()
            ),
            return_exceptions=True,
        )
        self._ensure_reconcile_task()
        self._signal_update()

    async def async_stop(self, *, clear_intent: bool = True) -> None:
        stop_intent_generation: int | None = None
        if clear_intent:
            stop_intent_generation = self.next_media_intent("stop")
            self.desired_playing = False
            self._startup_restore_pending = False
            self._startup_restore_deadline_monotonic = None
            self._startup_restore_intent_generation = None
        try:
            await asyncio.wait_for(self._cancel_background_recovery(), timeout=3.0)
        except Exception as err:
            _LOGGER.warning(
                "M1S group STOP recovery-task cleanup incomplete: %s", err
            )

        async def _normal_stop() -> None:
            async with self._lock:
                # Explicit STOP must silence hub-side aplay before waiting for
                # FFmpeg/tasks/TCP teardown. Otherwise ALSA can drain already
                # buffered PCM and repeat the last audible fragment. Invalidate
                # active member writer generations first so the intentional
                # remote close cannot schedule a recovery detach race.
                active_members = [
                    member
                    for member in self.members.values()
                    if member.writer is not None and self._member_online(member)
                ]
                for member in active_members:
                    member.generation += 1
                results = await asyncio.gather(
                    *(
                        self.hass.async_add_executor_job(
                            member.client.run_command, GROUP_STOP_COMMAND
                        )
                        for member in active_members
                    ),
                    return_exceptions=True,
                )
                for member, result in zip(active_members, results, strict=False):
                    if isinstance(result, Exception):
                        _LOGGER.debug(
                            "M1S group pre-stop remote cleanup failed %s: %s",
                            member.diagnostic_name,
                            result,
                        )
                await self._stop_stream_locked(
                    stop_members=True,
                    reason="user_stop",
                    member_remote_cleanup=False,
                )

        try:
            try:
                await asyncio.wait_for(
                    _normal_stop(), timeout=MANUAL_RESET_NORMAL_STOP_TIMEOUT
                )
            except asyncio.TimeoutError:
                _LOGGER.warning(
                    "M1S group normal STOP timed out; forcing transport reset"
                )
                await self.async_force_reset(reason="user_stop_timeout")
        finally:
            if self.media_intent_is_current(stop_intent_generation):
                await self._resume_suspended_individuals()
            self._signal_update()

    async def async_force_reset(self, *, reason: str = "manual_reset") -> None:
        """Hard-reset only the shared group audio transport.

        This is stronger than STOP and is safe to call when a queue-full /
        resynchronisation path leaves the group stuck.  It never touches the
        individual receiver on 12346 or the Zigbee UART bridge on 1886.
        """
        _LOGGER.warning("M1S group hard transport reset requested reason=%s", reason)
        reset_intent_generation = self.next_media_intent(reason)

        # Disable every automatic restart path first.  The next user Play starts
        # a completely new timeline instead of inheriting a stuck recovery task.
        self.desired_playing = False
        self._startup_restore_pending = False
        self._startup_restore_deadline_monotonic = None
        self._startup_restore_intent_generation = None
        self._watchdog_attempts = 0
        self._last_failure = reason
        self._last_full_resync_reason = reason
        self._playout_epoch_monotonic = None
        self._generation += 1

        try:
            await asyncio.wait_for(self._cancel_background_recovery(), timeout=3.0)
        except Exception as err:
            _LOGGER.warning(
                "M1S group reset: recovery-task cleanup incomplete: %s", err
            )

        async def _normal_reset_stop() -> None:
            async with self._lock:
                await self._stop_stream_locked(
                    stop_members=True, reason=reason
                )

        normal_stopped = False
        try:
            await asyncio.wait_for(
                _normal_reset_stop(), timeout=MANUAL_RESET_NORMAL_STOP_TIMEOUT
            )
            normal_stopped = True
        except Exception as err:
            _LOGGER.warning(
                "M1S group reset: normal stop timed out/failed: %s", err
            )

        if not normal_stopped:
            # Emergency HA-side cleanup.  Do not await objects that may be the
            # reason the group is wedged.  Invalidate generations, cancel known
            # tasks, kill FFmpeg, and forget every queue/socket reference.
            current = asyncio.current_task()
            for attr in (
                "broadcast_task",
                "stderr_task",
                "stable_task",
                "health_task",
                "reconcile_task",
                "watchdog_task",
                "slow_retry_task",
                "periodic_receiver_resync_task",
            ):
                task = getattr(self, attr, None)
                setattr(self, attr, None)
                if task and task is not current and not task.done():
                    task.cancel()

            process = self.ffmpeg
            self.ffmpeg = None
            self._ffmpeg_nice_applied = False
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                with suppress(Exception):
                    await asyncio.wait_for(process.wait(), timeout=1.0)

            for member in list(self.members.values()):
                member.generation += 1
                prepare_task = member.prepare_task
                member.prepare_task = None
                if prepare_task and prepare_task is not current and not prepare_task.done():
                    prepare_task.cancel()
                task = member.writer_task
                member.writer_task = None
                if task and task is not current and not task.done():
                    task.cancel()
                receiver_health_task = member.receiver_health_task
                member.receiver_health_task = None
                if (
                    receiver_health_task
                    and receiver_health_task is not current
                    and not receiver_health_task.done()
                ):
                    receiver_health_task.cancel()
                member.shared_cursor = None
                writer = member.writer
                member.writer = None
                if member.rt_link:
                    member.rt_link.close()
                    member.rt_link = None
                member.join_at_sequence = None
                member.ready_for_fanout = False
                member.consecutive_drain_timeouts = 0
                member.lag_since_monotonic = None
                member.lag_peak_chunks = 0
                if writer is not None:
                    with suppress(Exception):
                        writer.close()
                member.state = self._idle_member_state(member)

        # Always clean the remote GROUP receiver on every reachable member.
        # GROUP_STOP_COMMAND is scoped to port 12347 + group FIFO/PIDs only.
        async def _remote_cleanup(member: GroupMember) -> None:
            if not self._member_online(member):
                return
            try:
                await asyncio.wait_for(
                    self.hass.async_add_executor_job(
                        member.client.run_command, GROUP_STOP_COMMAND
                    ),
                    timeout=MANUAL_RESET_REMOTE_TIMEOUT,
                )
            except Exception as err:
                member.last_error = f"group reset cleanup: {err}"
                _LOGGER.warning(
                    "M1S group reset remote cleanup failed %s: %s",
                    member.diagnostic_name,
                    err,
                )

        await asyncio.gather(
            *(_remote_cleanup(member) for member in list(self.members.values())),
            return_exceptions=True,
        )

        self._sequence = 0
        self._rt_extra_chunks = 0
        self._pcm_history.clear()
        self._transport_batch_origin = 0
        self._transport_released_sequence = 0
        self._stream_started_monotonic = None
        self._last_pcm_monotonic = None
        self._gain_ramp_remaining = 0
        for member in self.members.values():
            member.shared_cursor = None
            if member.writer is None:
                member.state = self._idle_member_state(member)
        if self.media_intent_is_current(reset_intent_generation):
            await self._resume_suspended_individuals()
        self._signal_update()

    async def async_manual_resync(self, *, reason: str = "manual_resync") -> None:
        """Realign the group with one user-requested shared-timeline restart."""
        now = time.monotonic()
        if self._last_manual_resync_monotonic is not None:
            age = now - self._last_manual_resync_monotonic
            if age < MANUAL_GROUP_RESYNC_COOLDOWN_SECONDS:
                self._manual_resync_skipped_reason = (
                    f"cooldown:{round(MANUAL_GROUP_RESYNC_COOLDOWN_SECONDS - age, 1)}s"
                )
                _LOGGER.warning(
                    "M1S group manual resync ignored by cooldown reason=%s "
                    "remaining=%.1fs",
                    reason,
                    MANUAL_GROUP_RESYNC_COOLDOWN_SECONDS - age,
                )
                self._signal_update()
                return
        if not self.desired_playing or not self.media_url:
            self._manual_resync_skipped_reason = "not_playing"
            self._signal_update()
            return

        eligible_count = sum(1 for member in self.members.values() if self._eligible(member))
        if eligible_count < PERIODIC_RECEIVER_RESYNC_MIN_MEMBERS:
            self._manual_resync_skipped_reason = "less_than_two_eligible_hubs"
            self._signal_update()
            return

        self._last_manual_resync_monotonic = now
        self._manual_resync_skipped_reason = None
        self._receiver_resync_count += 1
        self._last_receiver_resync_monotonic = now
        self._last_receiver_resync_reason = reason
        _LOGGER.warning(
            "M1S group manual shared-timeline resync requested reason=%s "
            "eligible_hubs=%s",
            reason,
            eligible_count,
        )
        async with self._lock:
            await self._restart_stream_locked(reason=reason)
        self._ensure_reconcile_task()
        self._signal_update()

    async def async_shutdown(self) -> None:
        self._shutting_down = True
        await self._cancel_background_recovery()
        async with self._lock:
            await self._stop_stream_locked(stop_members=True, reason="shutdown")

    async def async_set_volume(self, volume: float) -> None:
        """Set selected hubs' shared volumes without touching the group clock."""
        normalized = self.normalize_volume(volume)
        self.volume = normalized
        self._applied_volume = normalized
        self._local_volume_revision += 1
        for member in self.members.values():
            if member.selected and member.entry_id not in self.individual_intent:
                self._sync_member_volume(member)
                self._request_member_gain(member)
        async_dispatcher_send(self.hass, media_group_volume_signal())
        self._signal_update()

    async def async_set_muted(self, muted: bool) -> None:
        """Mute or unmute the local ALSA controls without restarting audio."""
        normalized = bool(muted)
        self.muted = normalized
        self._applied_muted = normalized
        for member in self.active_members:
            self._request_member_gain(member)
        self._signal_update()

    def set_member_muted(self, entry_id: str, muted: bool) -> None:
        """Mute one hub's group receiver without muting the whole group."""
        member = self.members.get(entry_id)
        if member is None:
            return
        normalized = bool(muted)
        if member.muted_in_group == normalized:
            return
        member.muted_in_group = normalized
        if member.writer is not None:
            self._request_member_gain(member)
        self._signal_update()

    def _sync_member_volume(self, member: GroupMember) -> None:
        if member.local_volume_revision == self._local_volume_revision:
            return
        player = self.hass.data.get(DOMAIN, {}).get(DATA_RADIO_PLAYERS, {}).get(member.entry_id)
        if player is not None:
            player._update_shared_volume_level(self.volume)
        member.local_volume_revision = self._local_volume_revision

    def _member_local_gain(self, member: GroupMember) -> float:
        if self.muted or member.muted_in_group:
            return 0.0
        player = self.hass.data.get(DOMAIN, {}).get(DATA_RADIO_PLAYERS, {}).get(member.entry_id)
        return player._effective_gain() if player is not None else self._effective_gain()

    def _request_member_gain(self, member: GroupMember) -> None:
        if member.local_audio is not None:
            member.local_audio.request_gain(self._member_local_gain(member))

    @staticmethod
    def normalize_volume(volume: float) -> float:
        """Quantize group volume in uniform 0.01 percentage-point steps."""
        if not -float("inf") < volume < float("inf"):
            raise ValueError("Volume must be finite")
        volume = max(0.0, min(1.0, float(volume)))
        quantized = round(volume / 0.0001) * 0.0001
        return max(0.0, min(1.0, round(quantized, 4)))

    def _effective_gain(self) -> float:
        if self._applied_muted:
            return 0.0
        return max(0.0, min(1.0, float(self._applied_volume)))

    def _reset_live_gain(self) -> None:
        target = self._effective_gain()
        self._gain_current = target
        self._gain_target = target
        self._gain_ramp_start = target
        self._gain_ramp_remaining = 0

    def _apply_live_pcm_gain(self, chunk: bytes) -> bytes:
        """Send unchanged PCM; each hub applies its own shared local gain."""
        return chunk

    async def _restart_stream_locked(self, reason: str) -> None:
        """Restart the shared SOURCE timeline, never because one member is slow.

        Member failures are handled by isolation + late rejoin.  A global restart
        is reserved for user Play/source/FFmpeg health failures.

        For an explicit user Play while another group source is already active,
        silence the hub-side GROUP receivers *before* tearing down FFmpeg/TCP.
        This mirrors the clean explicit-STOP path and prevents buffered audio from
        the previous source being drained/repeated during a YT/YTM -> radio (or
        any source -> source) transition.  The later detach therefore skips a
        second remote STOP.
        """
        member_remote_cleanup = True
        if reason == "user_play":
            active_members = [
                member
                for member in self.members.values()
                if member.writer is not None and self._member_online(member)
            ]
            if active_members:
                # Invalidate the current writer generations before the intentional
                # remote receiver close, otherwise a writer-finally path may race
                # the controlled source switch and schedule a recovery detach.
                for member in active_members:
                    member.generation += 1
                results = await asyncio.gather(
                    *(
                        self.hass.async_add_executor_job(
                            member.client.run_command, GROUP_STOP_COMMAND
                        )
                        for member in active_members
                    ),
                    return_exceptions=True,
                )
                for member, result in zip(active_members, results, strict=False):
                    if isinstance(result, Exception):
                        _LOGGER.debug(
                            "M1S group source-switch pre-stop failed %s: %s",
                            member.diagnostic_name,
                            result,
                        )
                # The active receivers were already stopped above; do not send a
                # second GROUP_STOP_COMMAND while detaching the old transport.
                member_remote_cleanup = False

        await self._stop_stream_locked(
            stop_members=True,
            reason=reason,
            member_remote_cleanup=member_remote_cleanup,
        )
        if not self.desired_playing or not self.media_url:
            return

        manual_group_resync = reason in ("manual_resync", "service_resync")
        await asyncio.gather(
            *(
                self._suspend_individual_for_group(member)
                for member in self.members.values()
                if member.selected
            )
        )

        eligible = [m for m in self.members.values() if self._eligible(m)]
        # Only the persisted user preference may select the legacy backend.
        self.rt_fallback = None
        self.rt_enabled = self.rt_preferred
        required_ready_members = (
            min(len(eligible), PERIODIC_RECEIVER_RESYNC_MIN_MEMBERS)
            if manual_group_resync
            else 1
        )
        prepare_tasks: list[asyncio.Task] = []
        for member in eligible:
            task = self._schedule_member_prepare(member, initial=True)
            if task is not None:
                prepare_tasks.append(task)

        # Google-Home-like startup policy: establish a small initial cohort, not
        # a hard all-members barrier.  Start as soon as one hub is ready, allow a
        # short grace window for other healthy hubs, and let the rest join later.
        pending = set(prepare_tasks)
        deadline = time.monotonic() + START_FIRST_MEMBER_TIMEOUT
        while pending and not self.active_members:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done, pending = await asyncio.wait(
                pending,
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                break

        if self.active_members and pending:
            # Preparation continues independently during this tiny cohort window.
            if manual_group_resync:
                done, pending = await asyncio.wait(
                    pending,
                    timeout=MANUAL_GROUP_RESYNC_COHORT_SECONDS,
                    return_when=asyncio.ALL_COMPLETED,
                )
            else:
                await asyncio.sleep(START_COHORT_GRACE_SECONDS)

        if self.rt_enabled:
            if pending:
                await asyncio.wait(pending, timeout=2.5)
        if len(self.active_members) < required_ready_members:
            self._last_failure = "no_group_member_ready"
            if manual_group_resync:
                ready_before_abort = len(self.active_members)
                self._manual_resync_skipped_reason = "cohort_not_ready"
                await self._stop_stream_locked(
                    stop_members=True,
                    reason="manual_resync_cohort_not_ready",
                )
                _LOGGER.warning(
                    "M1S group manual resync aborted because only %s/%s "
                    "required receivers were ready",
                    ready_before_abort,
                    required_ready_members,
                )
                return
            _LOGGER.warning(
                "M1S group Play has no ready receiver yet; keeping intent and "
                "retrying members in background"
            )
            return

        await self._start_ffmpeg_locked()

    async def _start_ffmpeg_locked(self) -> None:
        if not self.media_url or not self.desired_playing:
            return
        ffmpeg = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
        args = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "warning",
        ]
        if urlsplit(self.media_url).scheme.lower() in ("http", "https"):
            args.extend(
                [
                    "-reconnect",
                    "1",
                    "-reconnect_streamed",
                    "1",
                    "-reconnect_delay_max",
                    "5",
                ]
            )
        args.extend([
            "-i",
            self.media_url,
            "-vn",
            "-ac",
            str(PCM_CHANNELS),
            "-ar",
            str(PCM_RATE),
            "-c:a",
            "pcm_s32le",
            "-f",
            "s32le",
            "pipe:1",
        ])
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as err:
            self._last_failure = "ffmpeg_not_found"
            raise RuntimeError("FFmpeg was not found") from err

        self.ffmpeg = process
        self._ffmpeg_nice_applied = self._try_set_ffmpeg_priority(process.pid)
        self._applied_volume = self.volume
        self._applied_muted = self.muted
        self._reset_live_gain()
        self._generation += 1
        generation = self._generation
        self._stream_intent_generation = self._intent_generation
        self.rt_finishing = False
        self._rt_epoch_us = None
        self.rt_history_rejoins = 0
        self._sequence = 0
        self._rt_extra_chunks = 0
        self._pcm_history.clear()
        self._transport_batch_origin = 0
        self._transport_released_sequence = 0
        self._rebuffer_events = 0
        self._silence_fill_events = 0
        self._source_rebuffering = False
        self._stream_started_monotonic = time.monotonic()
        self._last_drift_summary_monotonic = 0.0
        self._last_soft_resync_check_monotonic = self._stream_started_monotonic
        self._playout_epoch_monotonic = None
        self._last_pcm_monotonic = None
        for member in self.active_members:
            member.lag_since_monotonic = None
            member.lag_peak_chunks = 0
            member.rt_buffer_deferrals = 0
            member.rt_last_recovery = None
            member.ready_for_fanout = False
            member.shared_cursor = None
            member.join_at_sequence = 0
            member.state = "waiting_for_sync"

        self.broadcast_task = self.hass.async_create_background_task(
            self._broadcast_loop(process, generation),
            "aqara_m1s_group_pcm_broadcast",
        )
        self._start_metadata(generation)
        self.stderr_task = self.hass.async_create_background_task(
            self._stderr_loop(process, generation),
            "aqara_m1s_group_ffmpeg_stderr",
        )
        self.stable_task = self.hass.async_create_background_task(
            self._stable_watch(process, generation),
            "aqara_m1s_group_stable_watch",
        )
        self.health_task = self.hass.async_create_background_task(
            self._pcm_health_watch(process, generation),
            "aqara_m1s_group_pcm_health_watch",
        )
        self._ensure_periodic_receiver_resync_task()
        _LOGGER.info(
            "M1S group FFmpeg started pid=%s source=%s members=%s "
            "chunk_ms=%s initial_jitter_ms=%s prebuffer_ms=%s remote_prefill_ms=%s",
            process.pid,
            self._safe_media_for_log(self.media_url),
            [m.diagnostic_name for m in self.active_members],
            int(CHUNK_SECONDS * 1000),
            int(GROUP_JITTER_BUFFER_SECONDS * 1000),
            int(GROUP_PREBUFFER_SECONDS * 1000),
            round(self._prefill_target() * CHUNK_SECONDS * 1000),
        )

    @staticmethod
    def _try_set_ffmpeg_priority(pid: int) -> bool:
        """Best-effort moderate CPU priority; never fail group playback."""
        try:
            os.setpriority(os.PRIO_PROCESS, pid, FFMPEG_NICE_TARGET)
            return os.getpriority(os.PRIO_PROCESS, pid) <= FFMPEG_NICE_TARGET
        except (AttributeError, OSError, PermissionError) as err:
            _LOGGER.debug(
                "Could not apply group FFmpeg nice=%s to pid=%s: %s",
                FFMPEG_NICE_TARGET,
                pid,
                err,
            )
            return False

    async def _stop_stream_locked(
        self,
        *,
        stop_members: bool,
        reason: str,
        member_remote_cleanup: bool = True,
    ) -> None:
        self._source_rebuffering = False
        self._playout_epoch_monotonic = None
        self._rt_epoch_us = None
        self._generation += 1
        if self.rt_task:
            self.rt_task.cancel()
            self.rt_task = None
        self._cohort_alignment.reset()
        self._receiver_timing_guard.reset()
        self._last_timing_samples.clear()
        metadata_task, self.metadata_task = self.metadata_task, None
        if metadata_task is not None:
            metadata_task.cancel()
        self._clear_track_metadata()
        current = asyncio.current_task()
        broadcast_task = self.broadcast_task
        stderr_task = self.stderr_task
        self.broadcast_task = None
        self.stderr_task = None
        for attr in ("stable_task", "health_task"):
            task = getattr(self, attr)
            setattr(self, attr, None)
            if task and task is not current:
                await self._cancel_task(task)

        # Release the original pipe consumers before assigning discard readers.
        # A terminated process can still wait forever for a paused stdout pipe.
        await asyncio.gather(*(
            self._cancel_task(task)
            for task in (broadcast_task, stderr_task)
            if task is not None and task is not current
        ))
        process = self.ffmpeg
        self.ffmpeg = None
        self._ffmpeg_nice_applied = False
        if process is not None:
            await self._stop_ffmpeg_process(process, reason=reason)
        if stop_members:
            await asyncio.gather(
                *(
                    self._detach_member(
                        member.entry_id,
                        stop_remote=(
                            member_remote_cleanup and member.writer is not None
                        ),
                        new_state=self._idle_member_state(member),
                    )
                    for member in list(self.members.values())
                ),
                return_exceptions=True,
            )
        _LOGGER.info("M1S group stream stopped reason=%s", reason)

    async def _stop_ffmpeg_process(
        self, process: asyncio.subprocess.Process, *, reason: str
    ) -> None:
        """Discard stopped PCM/stderr while reaping; never forward it to hubs."""
        async def discard(reader: asyncio.StreamReader) -> None:
            while await reader.read(65536):
                pass

        drains = [
            self.hass.async_create_background_task(
                discard(reader), f"aqara_m1s_stopped_ffmpeg_{name}"
            )
            for name, reader in (("stdout", process.stdout), ("stderr", process.stderr))
            if reader is not None
        ]
        try:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
            try:
                await asyncio.wait_for(
                    process.wait(), timeout=GROUP_FFMPEG_TERMINATE_TIMEOUT
                )
            except asyncio.TimeoutError:
                _LOGGER.warning(
                    "M1S group FFmpeg did not exit after terminate "
                    "pid=%s reason=%s; killing process", process.pid, reason,
                )
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        process.kill()
                await asyncio.wait_for(
                    process.wait(), timeout=GROUP_FFMPEG_KILL_TIMEOUT
                )
            if drains:
                await asyncio.wait_for(
                    asyncio.gather(*drains), timeout=TASK_CANCEL_TIMEOUT
                )
        except BaseException:
            # The outer Stop deadline must not leave an unreferenced child alive.
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                with suppress(asyncio.TimeoutError, ProcessLookupError):
                    await asyncio.wait_for(
                        process.wait(), timeout=GROUP_FFMPEG_KILL_TIMEOUT
                    )
            if drains:
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        asyncio.gather(*drains, return_exceptions=True),
                        timeout=TASK_CANCEL_TIMEOUT,
                    )
            raise
        finally:
            for task in drains:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*drains, return_exceptions=True)

    def _idle_member_state(self, member: GroupMember) -> str:
        if not member.selected:
            return "excluded"
        if member.entry_id in self.sound_intent:
            return "playing_sound"
        if member.entry_id in self.individual_intent:
            return "playing_individual"
        if not self._member_online(member):
            return "offline"
        return "waiting_for_sync" if self.desired_playing else "idle"

    def _future_join_sequence(self) -> int:
        """Return a future global clock boundary for one late receiver."""
        target = self._sequence + SYNC_LEAD_CHUNKS
        boundary = JOIN_BOUNDARY_CHUNKS
        return ((target + boundary - 1) // boundary) * boundary

    def _set_member_retry(self, member: GroupMember, *, failed: bool) -> None:
        if not failed:
            member.prepare_failures = 0
            member.next_prepare_monotonic = 0.0
            return
        member.prepare_failures = min(member.prepare_failures + 1, 8)
        delay = min(
            MEMBER_RETRY_MAX_SECONDS,
            MEMBER_RETRY_BASE_SECONDS * (2 ** (member.prepare_failures - 1)),
        )
        member.next_prepare_monotonic = time.monotonic() + delay

    async def _pace_frame(self, sequence: int) -> None:
        """Pace the common timeline and catch up after short HA stalls."""
        now = time.monotonic()
        if self._playout_epoch_monotonic is None:
            self._playout_epoch_monotonic = (
                now + PLAYOUT_START_MARGIN_SECONDS - (sequence * CHUNK_SECONDS)
            )

        deadline = self._playout_epoch_monotonic + (sequence * CHUNK_SECONDS)
        lag = now - deadline
        if lag > PLAYOUT_REBASE_THRESHOLD_SECONDS:
            shared_lags_ms = [
                int(
                    max(0, self._sequence - member.shared_cursor)
                    * CHUNK_SECONDS
                    * 1000
                )
                for member in self.ready_members
                if member.shared_cursor is not None
            ]
            self._playout_epoch_monotonic += lag + PLAYOUT_REBASE_MARGIN_SECONDS
            if self._rt_epoch_us is not None:
                self._rt_epoch_us += round((lag + PLAYOUT_REBASE_MARGIN_SECONDS) * 1_000_000)
            self._clock_rebase_count += 1
            deadline = self._playout_epoch_monotonic + (sequence * CHUNK_SECONDS)
            _LOGGER.warning(
                "M1S group playout clock rebased lag_ms=%s jitter_window_ms=%s "
                "ready_receivers=%s shared_history_ms=%s max_member_lag_ms=%s "
                "rebases=%s action=rebase_shared_clock",
                int(lag * 1000),
                int(GROUP_JITTER_BUFFER_SECONDS * 1000),
                len(self.ready_members),
                int(len(self._pcm_history) * CHUNK_SECONDS * 1000),
                max(shared_lags_ms, default=0),
                self._clock_rebase_count,
            )

        delay = deadline - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)

    def _rt2_recovery_ms(self, member: GroupMember, fault: str = "lag") -> int:
        """Only defer a soft transport fault for a live, recoverable RT2 stream."""
        link = member.rt_link
        cursor = member.shared_cursor
        if (not self.rt_enabled or link is None or member.detaching
                or not member.ready_for_fanout or member.writer is None or cursor is None):
            return 0
        lag = max(0, self._transport_released_sequence - cursor) * GROUP_TRANSPORT_PERIOD_MS
        budget = 0
        stamp = rt_group.now()
        remaining = link.remaining_ms(stamp)
        if member.writer.is_closing() or link.control_closed():
            reason = "closed"
        elif member.stale_health_samples:
            reason = "alsa"
        elif not self._pcm_history or cursor < self._pcm_history[0][0]:
            reason = "history"
        else:
            budget = link.recovery_ms(lag, remaining=remaining)
            reason = "buffered" if budget else "no_safe_reserve"
        member.rt_last_recovery = {
            "fault": fault, "reason": reason, "lag_ms": lag, "reported_ms": link.buffer_ms,
            **link.reserve_details(stamp),
            "remaining_ms": remaining, "budget_ms": budget,
        }
        return budget

    def _schedule_isolate_member(self, member: GroupMember, *, reason: str) -> None:
        if member.detaching:
            return
        member.detaching = True
        member.last_error = reason
        member.state = "waiting_for_sync"
        self._set_member_retry(member, failed=True)
        _LOGGER.warning(
            "M1S group quarantining affected member member=%s reason=%s "
            "retry_in=%.1fs healthy_receivers=%s "
            "action=isolate_member_keep_group_clock",
            member.diagnostic_name,
            reason,
            max(0.0, member.next_prepare_monotonic - time.monotonic()),
            [m.diagnostic_name for m in self.ready_members if m.entry_id != member.entry_id],
        )

        async def _runner() -> None:
            try:
                await self._detach_member(
                    member.entry_id,
                    stop_remote=False,
                    new_state=(
                        "offline" if not self._member_online(member)
                        else "waiting_for_sync"
                    ),
                )
                if self._member_online(member):
                    await self._remote_group_stop(member)
            finally:
                member.detaching = False
                self._signal_update()

        self.hass.async_create_background_task(
            _runner(), f"aqara_m1s_group_isolate_{member.entry_id}"
        )

    def _schedule_member_prepare(
        self, member: GroupMember, *, initial: bool
    ) -> asyncio.Task | None:
        """Prepare one receiver without allowing it to block healthy members."""
        existing = member.prepare_task
        if existing is not None and not existing.done():
            return existing

        async def _runner() -> bool:
            try:
                return await self._prepare_member(member, initial=initial)
            finally:
                if member.prepare_task is asyncio.current_task():
                    member.prepare_task = None

        task = self.hass.async_create_background_task(
            _runner(), f"aqara_m1s_group_prepare_{member.entry_id}"
        )
        member.prepare_task = task
        return task

    async def _prepare_member(self, member: GroupMember, *, initial: bool) -> bool:
        if not self._eligible(member) or member.writer is not None:
            return False
        # The single player intentionally keeps its remote receiver warm after
        # Stop. Repeat the scoped 12346 cleanup on a retry so ALSA is free for
        # the next 12347 aplay attempt without delaying a clean first handoff.
        if not member.individual_suspended or member.last_error is not None:
            await self._suspend_individual_for_group(member)
        if not self._eligible(member) or member.writer is not None:
            return False
        member.last_prepare_attempt_monotonic = time.monotonic()
        member.generation += 1
        generation = member.generation
        writer: asyncio.StreamWriter | None = None
        try:
            if member.local_audio is None:
                raise RuntimeError("Local hub audio is not configured")
            self._sync_member_volume(member)
            await member.local_audio.async_prepare(self._member_local_gain(member))
            if member.generation != generation or not self._eligible(member):
                raise asyncio.CancelledError
            native = self.rt_enabled
            if native:
                peer = await rt_install.ensure(self, member)
                if member.generation != generation or not self._eligible(member):
                    raise asyncio.CancelledError
                command = GROUP_STOP_COMMAND + "\n" + rt_group.launch(member.client.host, peer)
            else:
                command = GROUP_START_COMMAND
            await asyncio.wait_for(
                self.hass.async_add_executor_job(
                    member.client.run_command, command
                ),
                timeout=MEMBER_REMOTE_START_TIMEOUT,
            )
            if native:
                member.rt_link = await rt_group.Link.connect(member.client.host)
            last_error: Exception | None = None
            for _ in range(MEMBER_CONNECT_ATTEMPTS):
                try:
                    _, writer = await asyncio.wait_for(
                        asyncio.open_connection(member.client.host, GROUP_PORT),
                        timeout=MEMBER_CONNECT_TIMEOUT,
                    )
                    break
                except (OSError, asyncio.TimeoutError) as err:
                    last_error = err
                    await asyncio.sleep(MEMBER_CONNECT_RETRY_DELAY)
            if writer is None:
                raise ConnectionError(f"group receiver unavailable: {last_error}")
            if native:
                await member.rt_link.ready()
            if member.generation != generation or not self._eligible(member):
                raise asyncio.CancelledError

            sock = writer.get_extra_info("socket")
            if sock is not None:
                with suppress(OSError):
                    import socket
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    sock.setsockopt(
                        socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_SNDBUF_BYTES
                    )
            transport = getattr(writer, "transport", None)
            if transport is not None:
                with suppress(Exception):
                    transport.set_write_buffer_limits(
                        high=WRITER_HIGH_WATER_BYTES,
                        low=WRITER_LOW_WATER_BYTES,
                    )

            member.writer = writer
            member.shared_cursor = None
            member.detaching = False
            member.ready_for_fanout = False
            member.aligned_since_monotonic = None
            member.last_receiver_health = None
            member.lag_since_monotonic = None
            member.lag_peak_chunks = 0
            member.consecutive_drain_timeouts = 0
            member.stale_health_samples = 0
            member.last_stale_reason = None
            self._reset_member_adaptive_sync(member)
            member.join_at_sequence = self._sequence if self.ffmpeg_running else 0
            member.state = "waiting_for_sync"

            # A late TCP connection is staged without sending historical audio.
            # Only a common prefill may admit it; catching up the sender's cursor
            # says nothing about PCM still buffered in the receiver.
            if self.ffmpeg_running and not self._cohort_realigning:
                await self._prime_late_join_member(member, generation)

            _LOGGER.info(
                "M1S group member prepared name=%s ready=%s join_at_sequence=%s current=%s",
                member.diagnostic_name,
                member.ready_for_fanout,
                member.join_at_sequence,
                self._sequence,
            )
            self._signal_update()
            return True
        except asyncio.CancelledError:
            # Detach invalidates the member before cancelling preparation. A TCP
            # connection obtained just then must not survive as an orphan writer.
            if writer is not None:
                writer.close()
            if member.rt_link:
                member.rt_link.close()
                member.rt_link = None
            raise
        except Exception as err:
            if writer:
                writer.close()
            if member.rt_link:
                member.rt_link.close()
                member.rt_link = None
            member.rt_peer = None
            member.last_error = str(err)
            member.ready_for_fanout = False
            self._set_member_retry(member, failed=True)
            member.state = (
                "offline" if not self._member_online(member) else "waiting_for_sync"
            )
            _LOGGER.warning("M1S group skipped %s: %s", member.diagnostic_name, err)
            if member.writer_task is not None:
                task = member.writer_task
                member.writer_task = None
                await self._cancel_task(task)
            writer = member.writer
            member.writer = None
            member.shared_cursor = None
            if writer is not None:
                with suppress(Exception):
                    writer.close()
                with suppress(Exception):
                    await asyncio.wait_for(
                        writer.wait_closed(), timeout=WRITER_CLOSE_TIMEOUT
                    )
            with suppress(Exception):
                await asyncio.wait_for(
                    self.hass.async_add_executor_job(
                        member.client.run_command, GROUP_STOP_COMMAND
                    ),
                    timeout=MEMBER_REMOTE_STOP_TIMEOUT,
                )
            self._signal_update()
            return False

    def _start_member_writer(self, member: GroupMember, generation: int) -> None:
        if (
            member.writer is None
            or member.shared_cursor is None
            or member.generation != generation
        ):
            return
        if member.writer_task is not None and not member.writer_task.done():
            return
        member.writer_task = self.hass.async_create_background_task(
            self._member_writer_loop(member, generation),
            f"aqara_m1s_group_writer_{member.entry_id}",
        )

    async def _write_member_burst(
        self, member: GroupMember, payload: bytes, *, stage: str
    ) -> None:
        """Write one bounded prefill/catch-up burst before live queue fanout."""
        writer = member.writer
        if writer is None or not payload:
            return
        writer.write(self._member_payload(member, payload))
        try:
            await asyncio.wait_for(writer.drain(), timeout=WRITER_DRAIN_TIMEOUT)
            member.consecutive_drain_timeouts = 0
        except asyncio.TimeoutError as err:
            member.consecutive_drain_timeouts += 1
            _LOGGER.warning(
                "M1S group receiver burst drain timeout member=%s stage=%s "
                "timeout=%ss consecutive=%s",
                member.diagnostic_name,
                stage,
                WRITER_DRAIN_TIMEOUT,
                member.consecutive_drain_timeouts,
            )
            raise err

    async def _prime_late_join_member(
        self, member: GroupMember, generation: int
    ) -> None:
        """Native joins run separately once the initial cohort has started."""
        if self.rt_enabled:
            return
        if member.generation != generation or not self._eligible(member):
            return
        self._cohort_alignment.request(
            time.monotonic(), f"returning_receiver:{member.client.host}"
        )
        _LOGGER.info(
            "M1S group late receiver staged member=%s host=%s "
            "action=wait_for_common_prefill ready=false",
            member.diagnostic_name, member.client.host,
        )

    def _schedule_rt_join(self, member: GroupMember) -> None:
        generation = member.generation
        async def run_join():
            try:
                await rt_group.rejoin(self, member, generation)
            except Exception as exc:
                if generation == member.generation and not self.rt_finishing:
                    self._schedule_isolate_member(member, reason=f"RT2 join: {exc}")
            finally:
                if member.prepare_task is asyncio.current_task():
                    member.prepare_task = None
                self._signal_update()
        member.prepare_task = self.hass.async_create_background_task(
            run_join(), f"m1s_single_rejoin_{member.entry_id}"
        )

    async def _realign_receiver_cohort(
        self, source_queue: asyncio.Queue[bytes], generation: int
    ) -> None:
        """Rebuild receivers at a broadcaster checkpoint, keeping FFmpeg alive.

        No independently primed receiver is admitted mid-timeline. Faults still
        isolate one member; only a coalesced recovery or confirmed timing change
        reaches this bounded common barrier.
        """
        async with self._lock:
            if (
                generation != self._generation or not self.desired_playing
                or self._shutting_down or not self.ffmpeg_running
                or not self.media_intent_is_current(self._stream_intent_generation)
            ):
                return
            cohort = [
                member for member in self.active_members
                if self._eligible(member) and member.prepare_task is None
            ]
            if not self._cohort_alignment.due(
                time.monotonic(), has_receivers=bool(cohort),
                has_healthy=any(member.ready_for_fanout for member in cohort),
            ):
                return
            if source_queue.empty():
                return
            intent_generation = self._stream_intent_generation
            reason = self._cohort_alignment.reason
            self._cohort_alignment.mark_attempt(time.monotonic())
            self._cohort_realigning = True
            _LOGGER.warning(
                "M1S group common receiver alignment reason=%s hosts=%s "
                "action=common_prefill_keep_source cooldown=%ss",
                reason, [member.client.host for member in cohort],
                COHORT_ALIGNMENT_COOLDOWN_SECONDS,
            )
            try:
                await asyncio.gather(*(
                    self._detach_member(
                        member.entry_id, stop_remote=True, new_state="waiting_for_sync"
                    ) for member in cohort
                ))
                if (
                    generation != self._generation or not self.desired_playing
                    or not self.media_intent_is_current(intent_generation)
                ):
                    return
                # A selected hub may have been claimed by a WAV/individual player
                # while the cleanup awaited network I/O. Never steal it back.
                prepares = [
                    self._schedule_member_prepare(member, initial=True)
                    for member in cohort if self._eligible(member)
                ]
                await asyncio.gather(
                    *(task for task in prepares if task is not None),
                    return_exceptions=True,
                )
                if (
                    generation != self._generation or not self.desired_playing
                    or not self.media_intent_is_current(intent_generation)
                ):
                    return
                self._pcm_history.clear()
                self._playout_epoch_monotonic = None
                await self._prime_initial_cohort(source_queue, generation)
                self._receiver_resync_count += 1
                self._last_receiver_resync_monotonic = time.monotonic()
                self._last_receiver_resync_reason = reason
                self._last_pcm_monotonic = time.monotonic()
            finally:
                self._cohort_realigning = False
                self._signal_update()

    async def _member_writer_loop(self, member: GroupMember, generation: int) -> None:
        """Drain one member from the single shared PCM history by sequence cursor."""
        writer = member.writer
        if writer is None or member.shared_cursor is None:
            return
        consecutive_timeouts = 0
        member_isolation_requested = False
        try:
            while member.generation == generation:
                payload: bytes | None = None
                sequence: int | None = None
                overflow_reason: str | None = None

                async with self._fanout_condition:
                    while member.generation == generation:
                        cursor = member.shared_cursor
                        if cursor is None:
                            return

                        if self._pcm_history:
                            oldest = self._pcm_history[0][0]
                            newest = self._pcm_history[-1][0]
                            lag_chunks = max(0, self._transport_released_sequence - cursor)
                            member.lag_peak_chunks = max(
                                member.lag_peak_chunks, lag_chunks
                            )

                            if cursor < oldest:
                                overflow_reason = (
                                    f"shared PCM cursor fell behind by "
                                    f"{int((oldest - cursor) * CHUNK_SECONDS * 1000)} ms; "
                                    f"history window={int(SHARED_FANOUT_SECONDS * 1000)} ms"
                                )
                                break

                            end = min(
                                cursor + GROUP_TRANSPORT_BATCH_CHUNKS,
                                next_batch_boundary(cursor, self._transport_batch_origin,
                                                    GROUP_TRANSPORT_PERIOD_MS, GROUP_TRANSPORT_TARGET_MS),
                                self._transport_released_sequence,
                                newest + 1,
                            )
                            if cursor < end:
                                index = cursor - oldest
                                sequence = cursor
                                payload = b"".join(
                                    self._member_chunk(member, self._pcm_history[i][1])
                                    for i in range(index, index + end - cursor)
                                )
                                member.shared_cursor = end
                                self._fanout_condition.notify_all()
                                if lag_chunks > GROUP_TRANSPORT_BATCH_CHUNKS:
                                    if member.lag_since_monotonic is None:
                                        member.lag_since_monotonic = time.monotonic()
                                else:
                                    member.lag_since_monotonic = None
                                break

                        await self._fanout_condition.wait()

                if overflow_reason is not None:
                    member.last_error = overflow_reason
                    _LOGGER.warning(
                        "M1S group shared-buffer overrun member=%s cursor=%s "
                        "oldest=%s current=%s reason=%s "
                        "action=isolate_member_keep_group_clock",
                        member.diagnostic_name,
                        member.shared_cursor,
                        self._pcm_history[0][0] if self._pcm_history else None,
                        self._sequence,
                        overflow_reason,
                    )
                    member_isolation_requested = True
                    self._schedule_isolate_member(member, reason=overflow_reason)
                    return

                if payload is None or sequence is None:
                    continue

                writer.write(payload)
                try:
                    await asyncio.wait_for(
                        writer.drain(), timeout=WRITER_DRAIN_TIMEOUT
                    )
                    consecutive_timeouts = 0
                    member.consecutive_drain_timeouts = 0
                except asyncio.TimeoutError:
                    consecutive_timeouts += 1
                    member.consecutive_drain_timeouts = consecutive_timeouts
                    decision = decide_group_sync_recovery(
                        consecutive_drain_timeouts=consecutive_timeouts
                    )
                    if not decision.requires_member_isolation:
                        _LOGGER.warning(
                            "M1S group first consecutive TCP drain timeout tolerated "
                            "member=%s seq=%s timeout=%ss action=keep_receiver",
                            member.diagnostic_name,
                            sequence,
                            WRITER_DRAIN_TIMEOUT,
                        )
                        continue
                    # The payload is already in TCP. Wait once more for that
                    # exact write, without sending it twice or pausing peers.
                    budget_ms = self._rt2_recovery_ms(member, "drain")
                    extra = min(
                        budget_ms / 1000,
                        (rt_group.BUFFER_MS - rt_group.BUFFER_MARGIN_MS) / 1000
                        - consecutive_timeouts * WRITER_DRAIN_TIMEOUT,
                    )
                    if extra > 0 and not self.rt_finishing:
                        member.rt_buffer_deferrals += 1
                        _LOGGER.info(
                            "RT2 buffered TCP retry member=%s wait_ms=%s",
                            member.diagnostic_name, round(extra * 1000),
                        )
                        try:
                            await asyncio.wait_for(writer.drain(), timeout=extra)
                        except asyncio.TimeoutError:
                            if (generation != member.generation or member.writer is not writer
                                    or member.detaching):
                                return
                            consecutive_timeouts += 1
                            member.consecutive_drain_timeouts = consecutive_timeouts
                        else:
                            if (generation != member.generation or member.writer is not writer
                                    or member.detaching):
                                return
                            consecutive_timeouts = member.consecutive_drain_timeouts = 0
                            continue
                    timeout_reason = (
                        f"{consecutive_timeouts} consecutive TCP drain timeouts, base "
                        f"{WRITER_DRAIN_TIMEOUT:.2f}s"
                    )
                    member_isolation_requested = True
                    _LOGGER.warning(
                        "M1S group confirmed TCP backpressure member=%s "
                        "seq=%s consecutive=%s "
                        "action=isolate_member_keep_group_clock",
                        member.diagnostic_name,
                        sequence,
                        consecutive_timeouts,
                    )
                    self._schedule_isolate_member(member, reason=timeout_reason)
                    return
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.warning("M1S group member writer failed %s: %s", member.diagnostic_name, err)
            member_isolation_requested = True
            self._schedule_isolate_member(
                member, reason=f"member writer failed: {err}"
            )
        finally:
            if member.generation == generation and not member_isolation_requested:
                self.hass.async_create_task(
                    self._detach_member(
                        member.entry_id,
                        stop_remote=True,
                        new_state=(
                            "offline"
                            if not self._member_online(member)
                            else "waiting_for_sync"
                        ),
                    )
                )

    async def _detach_member(
        self, entry_id: str, *, stop_remote: bool, new_state: str
    ) -> None:
        member = self.members.get(entry_id)
        if member is None:
            return
        member.generation += 1
        prepare_task = member.prepare_task
        if member.rt_link:
            member.rt_link.close()
            member.rt_link = None
        member.prepare_task = None
        task = member.writer_task
        member.writer_task = None
        health_task = member.receiver_health_task
        member.receiver_health_task = None
        member.shared_cursor = None
        writer = member.writer
        member.writer = None
        member.join_at_sequence = None
        member.ready_for_fanout = False
        member.aligned_since_monotonic = None
        member.last_receiver_health = None
        member.lag_since_monotonic = None
        member.lag_peak_chunks = 0
        member.consecutive_drain_timeouts = 0
        member.stale_health_samples = 0
        member.last_stale_reason = None
        self._reset_member_adaptive_sync(member)
        # Writers wait on the one shared condition; cancelling writer_task above
        # is enough to release this member without touching peers.
        if prepare_task and prepare_task is not asyncio.current_task():
            await self._cancel_task(prepare_task)
        if task and task is not asyncio.current_task():
            await self._cancel_task(task)
        if health_task and health_task is not asyncio.current_task():
            await self._cancel_task(health_task)
        if writer is not None:
            writer.close()
            with suppress(Exception):
                await asyncio.wait_for(
                    writer.wait_closed(), timeout=WRITER_CLOSE_TIMEOUT
                )
        if stop_remote and self._member_online(member):
            with suppress(Exception):
                await asyncio.wait_for(
                    self.hass.async_add_executor_job(
                        member.client.run_command, GROUP_STOP_COMMAND
                    ),
                    timeout=MEMBER_REMOTE_STOP_TIMEOUT,
                )
        member.state = new_state
        member.detaching = False
        if new_state == "offline":
            member.last_prepare_attempt_monotonic = 0.0
        self._signal_update()

    async def _remote_group_stop(self, member: GroupMember) -> None:
        with suppress(Exception):
            await asyncio.wait_for(
                self.hass.async_add_executor_job(
                    member.client.run_command, GROUP_STOP_COMMAND
                ),
                timeout=MEMBER_REMOTE_STOP_TIMEOUT,
            )

    def _prefill_target(self) -> int:
        # Preserve timing of finite streams such as YouTube and local files.
        if self.rt_enabled and str(self.media_id or "").startswith(RADIO_BROWSER_MEDIA_PREFIX):
            return 60
        return GROUP_REMOTE_PREFILL_CHUNKS

    async def _prime_initial_cohort(
        self, source_queue: asyncio.Queue[bytes], generation: int
    ) -> None:
        """Give every initial receiver the same real PCM cushion before clock start."""
        intent_generation = self._intent_generation
        prime_raw: list[bytes] = []
        target = self._prefill_target()
        while len(prime_raw) < target:
            try:
                prime_raw.append(source_queue.get_nowait())
            except asyncio.QueueEmpty:
                break

        if not prime_raw:
            return

        prime_pcm = [self._apply_live_pcm_gain(raw) for raw in prime_raw]
        payload = b"".join(prime_pcm)
        members = [m for m in self.active_members if m.generation > 0]
        if not members:
            return

        tasks = {
            member.entry_id: self.hass.async_create_background_task(
                self._write_member_burst(
                    member, payload, stage="initial_remote_prefill"
                ),
                f"aqara_m1s_group_initial_prefill_{member.entry_id}",
            )
            for member in members
        }
        member_generations = {member.entry_id: member.generation for member in members}
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        if (
            generation != self._generation or not self.desired_playing
            or not self.media_intent_is_current(intent_generation)
        ):
            return
        successful: list[GroupMember] = []
        for member, result in zip(members, results):
            if (
                member.generation != member_generations[member.entry_id]
                or member.writer is None or not self._eligible(member)
            ):
                continue
            if isinstance(result, BaseException):
                member.last_error = f"initial prefill failed: {result}"
                _LOGGER.warning(
                    "M1S group initial prefill failed member=%s error=%s",
                    member.diagnostic_name,
                    result,
                )
                self._schedule_isolate_member(
                    member, reason=f"initial prefill failed: {result}"
                )
                continue
            successful.append(member)

        if not successful:
            raise RuntimeError("no group receiver accepted initial PCM prefill")

        if self.rt_enabled:
            links = [m.rt_link for m in successful if m.rt_link]
            try:
                if len(links) != len(successful):
                    raise ConnectionError("RT missing during prefill")
                goal = await rt_group.start(links)
                if generation != self._generation or not self.desired_playing:
                    return
                # Block zero in HA monotonic time survives the loss of every
                # receiver. Keep the existing transport counter and pacing.
                self._rt_epoch_us = goal
            except Exception:
                self._last_failure = "rt2_arm_failed"
                raise
            if self.rt_task:
                self.rt_task.cancel()
            self.rt_task = self.hass.async_create_background_task(
                rt_group.monitor(self, generation), "m1s_rt_clock"
            )

        async with self._fanout_lock:
            for chunk in prime_pcm:
                self._pcm_history.append((self._sequence, chunk))
                self._sequence += 1
            self._transport_batch_origin = self._sequence
            self._transport_released_sequence = self._sequence
            for member in successful:
                member.shared_cursor = self._sequence
                self._start_member_writer(member, member.generation)
                self._reset_member_drift_diagnostics(member)
                member.ready_for_fanout = True
                member.aligned_since_monotonic = time.monotonic()
                member.join_at_sequence = None
                member.state = "playing_group"

        self._cohort_alignment.mark_attempt(time.monotonic())
        self._receiver_timing_guard.reset()
        self._last_timing_samples.clear()

        _LOGGER.info(
            "M1S group initial receivers prefilled members=%s remote_prefill_ms=%s "
            "sequence=%s remaining_ha_buffer_ms=%s",
            [m.diagnostic_name for m in successful],
            int(len(prime_pcm) * CHUNK_SECONDS * 1000),
            self._sequence,
            int(source_queue.qsize() * CHUNK_SECONDS * 1000),
        )
        self._signal_update()

    async def _fanout_frame(self, chunk: bytes, sequence: int) -> None:
        """Publish one clocked frame once into the shared live fanout buffer."""
        async with self._fanout_condition:
            self._pcm_history.append((sequence, chunk))
            if sequence + 1 < next_batch_boundary(sequence, self._transport_batch_origin,
                                                  GROUP_TRANSPORT_PERIOD_MS, GROUP_TRANSPORT_TARGET_MS):
                return
            self._transport_released_sequence = sequence + 1
            # Every writer wakes against the same sequence space.  No PCM is copied
            # into per-member HA queues, so a temporary slow consumer cannot create
            # a second logical timeline.
            self._fanout_condition.notify_all()

    async def _flush_fanout_tail(self, generation: int) -> None:
        """Release a short EOF burst without replaying data after Stop/replacement."""
        if generation == self._generation:
            self.rt_finishing = True
        async def drain_tail() -> None:
            async with self._fanout_condition:
                if generation != self._generation or not self.desired_playing:
                    return
                self._transport_released_sequence = self._sequence
                self._fanout_condition.notify_all()
                while (
                    generation == self._generation and self.desired_playing
                    and any(
                        member.shared_cursor is not None
                        and member.shared_cursor < self._sequence
                        for member in self.ready_members
                    )
                ):
                    # Cursors advance before write(); never hold up EOF for a slow hub.
                    await self._fanout_condition.wait()

        try:
            await asyncio.wait_for(drain_tail(), timeout=WRITER_DRAIN_TIMEOUT)
            if generation == self._generation and self.rt_enabled:
                if self.rt_task:
                    self.rt_task.cancel()
                    self.rt_task = None
                await asyncio.wait_for(asyncio.gather(*(
                    m.rt_link.drain(m.writer) for m in self.ready_members
                    if m.rt_link and m.writer
                ), return_exceptions=True), rt_group.BUFFER_MS / 1000 + 2.0)
        except asyncio.TimeoutError:
            pass

    @staticmethod
    def _member_payload(member: GroupMember, payload: bytes) -> bytes:
        # Mute is local too; every receiver retains the exact common PCM sequence.
        return payload

    @staticmethod
    def _reset_member_adaptive_sync(member: GroupMember) -> None:
        member.adaptive_rate = 1.0
        member.adaptive_target_rate = 1.0
        member.adaptive_delay_ema = None
        member.adaptive_error_frames = None
        member.adaptive_last_error_frames = None
        member.adaptive_integral = 0.0
        member.adaptive_last_update_monotonic = 0.0
        member.adaptive_health_monotonic = 0.0
        member.adaptive_resample_residual = 0.0

    @staticmethod
    def _median(values: list[float]) -> float:
        ordered = sorted(values)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[mid]
        return (ordered[mid - 1] + ordered[mid]) / 2.0

    def _update_adaptive_sync_rates(self) -> None:
        """Continuously steer member playout delays toward one common median.

        Positive error means the receiver has more ALSA audio queued and is
        therefore behind the group timeline.  It gets a rate > 1.0, which
        emits slightly fewer output frames for each source frame and lets it
        catch up.  A receiver ahead gets rate < 1.0 and is slowed slightly.
        """
        if not ADAPTIVE_SYNC_ENABLED:
            return
        now = time.monotonic()
        if (
            self._last_adaptive_sync_control_monotonic > 0.0
            and now - self._last_adaptive_sync_control_monotonic < 0.8
        ):
            return
        control_dt = (
            1.0
            if self._last_adaptive_sync_control_monotonic <= 0.0
            else max(
                0.25,
                min(15.0, now - self._last_adaptive_sync_control_monotonic),
            )
        )
        self._last_adaptive_sync_control_monotonic = now
        usable = [
            member
            for member in self.ready_members
            if member.adaptive_delay_ema is not None
            and member.adaptive_health_monotonic > 0.0
            and now - member.adaptive_health_monotonic
            <= ADAPTIVE_SYNC_HEALTH_MAX_AGE_SECONDS
        ]
        if len(usable) < ADAPTIVE_SYNC_MIN_MEMBERS:
            for member in self.ready_members:
                member.adaptive_target_rate = 1.0
                member.adaptive_rate += max(
                    -ADAPTIVE_SYNC_RATE_SLEW_PER_UPDATE,
                    min(
                        ADAPTIVE_SYNC_RATE_SLEW_PER_UPDATE,
                        1.0 - member.adaptive_rate,
                    ),
                )
            return

        median_delay = self._median(
            [float(member.adaptive_delay_ema) for member in usable]
        )
        for member in usable:
            error_frames = float(member.adaptive_delay_ema) - median_delay
            previous_error = member.adaptive_last_error_frames
            member.adaptive_error_frames = error_frames
            member.adaptive_last_error_frames = error_frames
            dt = control_dt
            member.adaptive_last_update_monotonic = now

            # Never carry integral wind-up through an alignment crossing.
            if (
                previous_error is not None
                and error_frames * previous_error < 0.0
            ):
                member.adaptive_integral = 0.0

            error_seconds = error_frames / PCM_RATE
            if abs(error_frames) <= ADAPTIVE_SYNC_DEADBAND_FRAMES:
                # Inside the sync window, retain the small learned clock
                # compensation instead of drifting away again.
                proportional = 0.0
            else:
                # For a large existing echo use proportional correction only;
                # integrate once we are close enough that the residual mostly
                # represents crystal-clock mismatch rather than position error.
                if abs(error_frames) <= ADAPTIVE_SYNC_INTEGRAL_GATE_FRAMES:
                    member.adaptive_integral += error_seconds * dt
                    member.adaptive_integral = max(
                        -ADAPTIVE_SYNC_INTEGRAL_LIMIT,
                        min(ADAPTIVE_SYNC_INTEGRAL_LIMIT, member.adaptive_integral),
                    )
                proportional = ADAPTIVE_SYNC_KP * error_seconds

            offset = proportional + ADAPTIVE_SYNC_KI * member.adaptive_integral
            offset = max(
                -ADAPTIVE_SYNC_MAX_RATE_OFFSET,
                min(ADAPTIVE_SYNC_MAX_RATE_OFFSET, offset),
            )
            member.adaptive_target_rate = 1.0 + offset
            delta = member.adaptive_target_rate - member.adaptive_rate
            delta = max(
                -ADAPTIVE_SYNC_RATE_SLEW_PER_UPDATE,
                min(ADAPTIVE_SYNC_RATE_SLEW_PER_UPDATE, delta),
            )
            new_rate = member.adaptive_rate + delta
            if abs(new_rate - member.adaptive_rate) >= 0.00005:
                member.adaptive_corrections += 1
            member.adaptive_rate = new_rate

        usable_entry_ids = {member.entry_id for member in usable}
        for member in self.ready_members:
            if member.entry_id not in usable_entry_ids:
                member.adaptive_target_rate = 1.0
                delta = 1.0 - member.adaptive_rate
                delta = max(
                    -ADAPTIVE_SYNC_RATE_SLEW_PER_UPDATE,
                    min(ADAPTIVE_SYNC_RATE_SLEW_PER_UPDATE, delta),
                )
                member.adaptive_rate += delta

        _LOGGER.debug(
            "M1S adaptive sync median_delay_frames=%.1f rates=%s errors_ms=%s",
            median_delay,
            {m.diagnostic_name: round(m.adaptive_rate, 6) for m in usable},
            {
                m.diagnostic_name: round((m.adaptive_error_frames or 0.0) * 1000 / PCM_RATE, 2)
                for m in usable
            },
        )

    def _adaptive_resample_member_chunk(
        self, member: GroupMember, chunk: bytes
    ) -> bytes:
        """Micro-resample one S32_LE mono chunk without stopping the stream."""
        rate = max(
            1.0 - ADAPTIVE_SYNC_MAX_RATE_OFFSET,
            min(1.0 + ADAPTIVE_SYNC_MAX_RATE_OFFSET, member.adaptive_rate),
        )
        if abs(rate - 1.0) <= ADAPTIVE_SYNC_RATE_BYPASS:
            return SILENCE_CHUNK if member.muted_in_group else chunk

        samples = array("i")
        samples.frombytes(chunk)
        if samples.itemsize != PCM_SAMPLE_BYTES:
            raise RuntimeError(
                f"Unsupported native int size for S32_LE PCM: {samples.itemsize}"
            )
        if sys.byteorder != "little":
            samples.byteswap()
        in_frames = len(samples)
        if in_frames < 2:
            return SILENCE_CHUNK if member.muted_in_group else chunk

        exact_out = (in_frames / rate) + member.adaptive_resample_residual
        out_frames = max(2, int(exact_out))
        member.adaptive_resample_residual = exact_out - out_frames

        if member.muted_in_group:
            return b"\x00" * (out_frames * PCM_SAMPLE_BYTES)

        out = array("i", [0]) * out_frames
        # Map both endpoints exactly.  With the tiny rate offsets used here this
        # is a smooth per-period interpolation and avoids sample drops/clicks.
        scale = (in_frames - 1) / (out_frames - 1)
        last = in_frames - 1
        for index in range(out_frames):
            src = index * scale
            left = int(src)
            if left >= last:
                out[index] = samples[last]
                continue
            frac = src - left
            a = samples[left]
            b = samples[left + 1]
            out[index] = int(a + ((b - a) * frac))

        if sys.byteorder != "little":
            out.byteswap()
        return out.tobytes()

    def _member_chunk(self, member: GroupMember, chunk: bytes) -> bytes:
        if not ADAPTIVE_SYNC_ENABLED:
            return chunk
        return self._adaptive_resample_member_chunk(member, chunk)

    async def _publish_period(
        self, chunk: bytes, source_queue: asyncio.Queue[bytes],
        generation: int, *, allow_fill: bool
    ) -> None:
        """Pace actual playout once. Look ahead only in the common transport."""
        tick = self._sequence - self._rt_extra_chunks
        await self._pace_frame(tick)
        if generation != self._generation or not self.desired_playing or self._shutting_down:
            return
        await self._fanout_frame(chunk, self._sequence)
        self._sequence += 1
        elapsed = tick + 1 - self._transport_batch_origin
        if (allow_fill and self.rt_enabled and not self.rt_finishing
                and elapsed >= 2 * RT_FILL_EVERY and elapsed % RT_FILL_EVERY == 0
                and self._transport_batch_origin + self._rt_extra_chunks < rt_group.BUFFER_CHUNKS
                and source_queue.qsize() > RT_SOURCE_RESERVE
                and generation == self._generation and self.desired_playing
                and not self._shutting_down):
            extra = self._apply_live_pcm_gain(source_queue.get_nowait())
            await self._fanout_frame(extra, self._sequence)
            self._sequence += 1
            self._rt_extra_chunks += 1
        self._last_pcm_monotonic = time.monotonic()

    async def _broadcast_loop(
        self, process: asyncio.subprocess.Process, generation: int
    ) -> None:
        """Feed the common clock from one bounded, session-local PCM queue."""
        if process.stdout is None or generation != self._generation:
            return

        source_queue = GroupSourceBuffer(self.media_id, self.media_url)
        self._source_queue = source_queue
        producer_done = asyncio.Event()
        producer_error: Exception | None = None

        async def _produce_pcm() -> None:
            nonlocal producer_error
            buffer = bytearray()
            try:
                while not self._shutting_down:
                    data = await process.stdout.read(CHUNK_BYTES * 8)
                    if not data:
                        if buffer and generation == self._generation and self.desired_playing:
                            await source_queue.put(bytes(buffer).ljust(CHUNK_BYTES, b"\x00"))
                        break
                    if generation != self._generation:
                        buffer.clear()
                        continue
                    buffer.extend(data)
                    while len(buffer) >= CHUNK_BYTES:
                        raw_chunk = bytes(buffer[:CHUNK_BYTES])
                        del buffer[:CHUNK_BYTES]
                        while (
                            generation == self._generation
                            and self.desired_playing
                            and not self._shutting_down
                        ):
                            try:
                                await asyncio.wait_for(
                                    source_queue.put(raw_chunk), timeout=0.05
                                )
                                break
                            except asyncio.TimeoutError:
                                continue
                        if (
                            generation != self._generation
                            or not self.desired_playing
                            or self._shutting_down
                        ):
                            buffer.clear()
                            break
            except asyncio.CancelledError:
                raise
            except Exception as err:
                producer_error = err
            finally:
                producer_done.set()

        producer_task = self.hass.async_create_background_task(
            _produce_pcm(), "aqara_m1s_group_pcm_producer"
        )
        rebuffering = False
        last_real_pcm_monotonic = time.monotonic()

        try:
            # Let FFmpeg build the same real jitter cushion used by the stable
            # individual player. For finite/short media, EOF releases startup early.
            prebuffer_started = time.monotonic()
            while (
                source_queue.qsize() < GROUP_PREBUFFER_CHUNKS
                and not producer_done.is_set()
                and generation == self._generation
                and self.desired_playing
                and not self._shutting_down
            ):
                await asyncio.sleep(0.01)

            if producer_error is not None:
                raise producer_error
            _LOGGER.info(
                "M1S group stable source buffer primed queued_ms=%s target_ms=%s "
                "prime_time_ms=%s",
                int(source_queue.qsize() * CHUNK_SECONDS * 1000),
                int(GROUP_PREBUFFER_SECONDS * 1000),
                int((time.monotonic() - prebuffer_started) * 1000),
            )

            await self._prime_initial_cohort(source_queue, generation)
            if not self.ready_members:
                raise RuntimeError("group has no aligned receiver after prefill")
            source_queue.playing = True

            while not self._shutting_down:
                if generation != self._generation or not self.desired_playing:
                    break

                staged = [
                    member for member in self.active_members
                    if not member.ready_for_fanout and self._eligible(member)
                    and member.prepare_task is None
                ]
                if self.rt_enabled:
                    if not self.rt_finishing:
                        for member in staged:
                            self._schedule_rt_join(member)
                elif staged:
                    self._cohort_alignment.request(
                        time.monotonic(), "returning_receivers"
                    )
                elif self._cohort_alignment.reason in (
                    "returning_receivers",
                ) or (self._cohort_alignment.reason or "").startswith("returning_receiver:"):
                    self._cohort_alignment.pending_since = None
                    self._cohort_alignment.reason = None
                if not self.rt_enabled and self._cohort_alignment.due(
                    time.monotonic(), has_receivers=bool(self.active_members),
                    has_healthy=bool(self.ready_members),
                ):
                    await self._realign_receiver_cohort(source_queue, generation)
                    if generation != self._generation or not self.desired_playing:
                        break
                    rebuffering = False
                    last_real_pcm_monotonic = time.monotonic()

                if producer_error is not None:
                    raise producer_error
                if producer_done.is_set() and source_queue.empty():
                    await self._flush_fanout_tail(generation)
                    break

                # Spend accumulated lookahead before falling back to the
                # existing rebuffer policy. Never insert PCM to grow a buffer.
                if self._rt_extra_chunks and source_queue.empty() and not rebuffering:
                    await self._pace_frame(self._sequence - self._rt_extra_chunks)
                    if generation == self._generation:
                        self._rt_extra_chunks -= 1
                    continue

                now = time.monotonic()
                if (
                    not rebuffering
                    and source_queue.empty()
                    and not producer_done.is_set()
                ):
                    rebuffering = True
                    self._source_rebuffering = True
                    self._rebuffer_events += 1
                    self._signal_update()
                    _LOGGER.warning(
                        "M1S group rebuffer started events=%s history_ms=%s",
                        self._rebuffer_events,
                        int(len(self._pcm_history) * CHUNK_SECONDS * 1000),
                    )

                raw_chunk: bytes | None = None
                if rebuffering:
                    if (
                        producer_done.is_set()
                        or source_queue.qsize() >= GROUP_REBUFFER_RESUME_CHUNKS
                    ):
                        rebuffering = False
                        self._source_rebuffering = False
                        self._signal_update()
                        _LOGGER.info(
                            "M1S group rebuffer ended queued_ms=%s",
                            int(source_queue.qsize() * CHUNK_SECONDS * 1000),
                        )
                    elif now - last_real_pcm_monotonic > GROUP_SOURCE_STALL_TIMEOUT:
                        raise RuntimeError(
                            f"group PCM source stalled for more than "
                            f"{GROUP_SOURCE_STALL_TIMEOUT:.1f}s"
                        )
                    else:
                        self._silence_fill_events += 1

                if not rebuffering:
                    try:
                        raw_chunk = source_queue.get_nowait()
                        last_real_pcm_monotonic = time.monotonic()
                    except asyncio.QueueEmpty:
                        if producer_done.is_set():
                            await self._flush_fanout_tail(generation)
                            break
                        if (
                            time.monotonic() - last_real_pcm_monotonic
                            > GROUP_SOURCE_STALL_TIMEOUT
                        ):
                            raise RuntimeError(
                                f"group PCM source stalled for more than "
                                f"{GROUP_SOURCE_STALL_TIMEOUT:.1f}s"
                            )
                        self._silence_fill_events += 1

                chunk = (
                    SILENCE_CHUNK
                    if raw_chunk is None
                    else self._apply_live_pcm_gain(raw_chunk)
                )
                # Reading ahead can reveal EOF up to 11 s earlier. While the
                # surplus is still queued, RT2 must see the same opportunity
                # to fill as it did with the original 4 s producer window.
                radio_surplus = (
                    source_queue.radio
                    and source_queue.qsize() >= GROUP_JITTER_BUFFER_CHUNKS
                )
                await self._publish_period(
                    chunk, source_queue, generation,
                    allow_fill=(
                        raw_chunk is not None
                        and (not producer_done.is_set() or radio_surplus)
                    ),
                )

        except asyncio.CancelledError:
            raise
        except Exception as err:
            self._last_failure = str(err)
            _LOGGER.warning("M1S group broadcaster failed: %s", err)
        finally:
            if self._source_queue is source_queue:
                self._source_queue = None
            if generation == self._generation:
                self._source_rebuffering = bool(self.desired_playing)
                self._signal_update()
            if not producer_task.done():
                producer_task.cancel()
            with suppress(asyncio.CancelledError):
                await producer_task
            if generation == self._generation and self.desired_playing:
                self._last_failure = self._last_failure or "ffmpeg_stream_ended"
                self._schedule_watchdog_restart()
                self._signal_update()

    async def _stderr_loop(
        self, process: asyncio.subprocess.Process, generation: int
    ) -> None:
        if process.stderr is None:
            return
        lines: list[str] = []
        try:
            while not self._shutting_down:
                line = await process.stderr.readline()
                if not line:
                    break
                if generation != self._generation:
                    continue
                text = line.decode(errors="replace").strip()
                if text:
                    lines.append(text)
                    lines = lines[-20:]
        except asyncio.CancelledError:
            raise
        finally:
            if process.returncode not in (None, 0) and lines:
                _LOGGER.warning("M1S group FFmpeg stderr: %s", " | ".join(lines))

    def _ensure_periodic_receiver_resync_task(self) -> None:
        """Keep long-running group playback from accumulating inter-hub drift."""
        if (
            not PERIODIC_RECEIVER_RESYNC_ENABLED
            or self._shutting_down
            or not self.desired_playing
        ):
            return
        if (
            self.periodic_receiver_resync_task is None
            or self.periodic_receiver_resync_task.done()
        ):
            self.periodic_receiver_resync_task = self.hass.async_create_background_task(
                self._periodic_receiver_resync_loop(),
                "aqara_m1s_group_periodic_receiver_resync",
            )

    async def _periodic_receiver_resync_loop(self) -> None:
        """Audit cached fresh timing; never rebuild for one noisy sample."""
        try:
            while self.desired_playing and not self._shutting_down:
                await asyncio.sleep(5.0)
                if not self.desired_playing or not self.ffmpeg_running:
                    continue
                if len(self.active_members) < PERIODIC_RECEIVER_RESYNC_MIN_MEMBERS:
                    continue

                now = time.monotonic()
                reference = (
                    self._last_soft_resync_check_monotonic
                    or self._stream_started_monotonic
                )
                if reference is None or now - reference < PERIODIC_RECEIVER_RESYNC_SECONDS:
                    continue

                self._last_soft_resync_check_monotonic = now
                await self._soft_receiver_resync_audit()
                self._signal_update()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            self._last_failure = str(err)
            _LOGGER.warning("M1S periodic soft receiver resync failed: %s", err)
        finally:
            if self.periodic_receiver_resync_task is asyncio.current_task():
                self.periodic_receiver_resync_task = None

    async def _soft_receiver_resync_audit(self) -> None:
        """Request a common alignment for confirmed relative queue changes.

        ALSA queue delay is only a proxy. Implausible/stale/slow samples and
        transport catch-up are not evidence of acoustic alignment or drift.
        """
        if self.rt_enabled or self._cohort_realigning:
            return
        now = time.monotonic()
        members = [
            member
            for member in self.ready_members
            if self._eligible(member) and member.aligned_since_monotonic is not None
            and now - member.aligned_since_monotonic >= DRIFT_DIAGNOSTICS_WARMUP_SECONDS
        ]
        if len(members) < PERIODIC_RECEIVER_RESYNC_MIN_MEMBERS:
            self._receiver_timing_guard.reset()
            return
        delays: dict[str, float] = {}
        samples: dict[str, float] = {}
        for member in members:
            health = member.last_receiver_health or {}
            delay = health.get("alsa_delay_frames")
            avail = health.get("alsa_avail_frames")
            buffer = health.get("alsa_buffer_frames")
            sample = health.get("sample_monotonic", 0.0)
            duration = health.get("probe_duration_seconds", float("inf"))
            if (
                health.get("stale") or health.get("alsa_state") != "RUNNING"
                or not health.get("tcp_established")
                or not all(isinstance(value, int) for value in (delay, avail, buffer))
                or not 0 <= delay <= buffer or not 0 <= avail <= buffer or buffer <= 0
                or not 0 <= now - sample <= GROUP_RECEIVER_HEALTH_INTERVAL_SECONDS * 2
                or duration > RECEIVER_TIMING_MAX_PROBE_SECONDS
                or member.shared_cursor is None
                or self._sequence - member.shared_cursor > 2
            ):
                self._receiver_timing_guard.confirmations = 0
                return
            samples[member.entry_id] = sample
            delays[member.entry_id] = delay * 1000 / PCM_RATE
        if any(samples[key] <= self._last_timing_samples.get(key, 0.0) for key in samples):
            return
        self._last_timing_samples = samples
        if self._receiver_timing_guard.observe(delays):
            self._cohort_alignment.request(now, "confirmed_relative_alsa_queue_change")

    @staticmethod
    def _parse_receiver_int(line: str) -> int | None:
        if ":" not in line:
            return None
        try:
            return int(line.split(":", 1)[1].strip().split()[0])
        except (IndexError, ValueError):
            return None

    def _parse_group_receiver_health(self, snapshot: str) -> dict[str, Any]:
        text = snapshot or ""
        upper = text.upper()
        tcp_stale_states = [
            state
            for state in ("FIN_WAIT", "CLOSE_WAIT", "LAST_ACK", "CLOSING")
            if state in upper
        ]
        has_established = "ESTABLISHED" in upper

        delay: int | None = None
        avail: int | None = None
        avail_max: int | None = None
        buffer_size: int | None = None
        state: str | None = None
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if line.startswith("state:"):
                state = line.split(":", 1)[1].strip()
            elif line.startswith("delay"):
                delay = self._parse_receiver_int(line)
            elif line.startswith("avail_max"):
                avail_max = self._parse_receiver_int(line)
            elif line.startswith("avail"):
                avail = self._parse_receiver_int(line)
            elif line.startswith("buffer_size"):
                buffer_size = self._parse_receiver_int(line)

        stale_reasons: list[str] = []
        if delay is not None and delay <= -GROUP_RECEIVER_STALE_DELAY_FRAMES:
            stale_reasons.append(f"alsa_delay:{delay}")
        if (
            avail is not None
            and buffer_size is not None
            and avail >= buffer_size * GROUP_RECEIVER_STALE_AVAIL_MULTIPLIER
        ):
            stale_reasons.append(f"alsa_avail:{avail}/{buffer_size}")

        return {
            "stale": bool(stale_reasons),
            "reason": ";".join(stale_reasons),
            "tcp_stale_states": tcp_stale_states,
            "tcp_established": has_established,
            "alsa_state": state,
            "alsa_delay_frames": delay,
            "alsa_avail_frames": avail,
            "alsa_avail_max_frames": avail_max,
            "alsa_buffer_frames": buffer_size,
        }

    async def _read_group_receiver_health(
        self, member: GroupMember
    ) -> dict[str, Any]:
        command = (
            f'echo "__tcp__"; netstat -an 2>/dev/null | grep {GROUP_PORT}; '
            'echo "__status__"; '
            'cat /proc/asound/card0/pcm0p/sub0/status 2>/dev/null; '
            'echo "__hw__"; '
            'cat /proc/asound/card0/pcm0p/sub0/hw_params 2>/dev/null'
        )
        started = time.monotonic()
        snapshot = await asyncio.wait_for(
            self.hass.async_add_executor_job(member.client.run_command, command),
            timeout=MEMBER_REMOTE_START_TIMEOUT,
        )
        result = self._parse_group_receiver_health(str(snapshot))
        result["probe_duration_seconds"] = time.monotonic() - started
        return result

    def _reset_member_drift_diagnostics(self, member: GroupMember) -> None:
        """Reset read-only drift measurements for a newly aligned receiver."""
        member.drift_started_monotonic = time.monotonic()
        member.drift_baseline_monotonic = None
        member.drift_baseline_frames = None
        member.drift_delta_ms = None
        member.drift_slope_frames_per_second = None
        member.drift_ms_per_minute = None
        member.drift_estimated_ppm = None
        member.drift_samples.clear()

    @staticmethod
    def _linear_slope(samples: deque[tuple[float, float]]) -> float | None:
        """Return least-squares slope in frames/second for diagnostic samples."""
        if len(samples) < DRIFT_DIAGNOSTICS_MIN_SAMPLES:
            return None
        points = list(samples)
        t0 = points[0][0]
        xs = [t - t0 for t, _ in points]
        ys = [value for _, value in points]
        mean_x = sum(xs) / len(xs)
        mean_y = sum(ys) / len(ys)
        denominator = sum((x - mean_x) ** 2 for x in xs)
        if denominator <= 0:
            return None
        return sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator

    def _record_member_drift_sample(
        self, member: GroupMember, sample_now: float, delay_frames: int
    ) -> None:
        """Measure ALSA delay trend without changing playback in any way."""
        if not DRIFT_DIAGNOSTICS_ENABLED:
            return
        if member.drift_started_monotonic is None:
            member.drift_started_monotonic = sample_now

        age = sample_now - member.drift_started_monotonic
        if age < DRIFT_DIAGNOSTICS_WARMUP_SECONDS:
            return

        if member.drift_baseline_frames is None:
            member.drift_baseline_frames = float(delay_frames)
            member.drift_baseline_monotonic = sample_now
            member.drift_samples.clear()
            member.drift_samples.append((sample_now, float(delay_frames)))
            _LOGGER.debug(
                "M1S GROUP DRIFT BASELINE member=%s delay_frames=%s delay_ms=%.3f "
                "warmup_s=%.0f action=measure_only",
                member.diagnostic_name,
                delay_frames,
                delay_frames * 1000 / PCM_RATE,
                DRIFT_DIAGNOSTICS_WARMUP_SECONDS,
            )
            return

        member.drift_samples.append((sample_now, float(delay_frames)))
        cutoff = sample_now - DRIFT_DIAGNOSTICS_HISTORY_SECONDS
        while member.drift_samples and member.drift_samples[0][0] < cutoff:
            member.drift_samples.popleft()

        member.drift_delta_ms = (
            (float(delay_frames) - member.drift_baseline_frames) * 1000 / PCM_RATE
        )
        slope = self._linear_slope(member.drift_samples)
        member.drift_slope_frames_per_second = slope
        if slope is None:
            member.drift_ms_per_minute = None
            member.drift_estimated_ppm = None
        else:
            member.drift_ms_per_minute = slope * 1000 / PCM_RATE * 60.0
            # This is an estimate from ALSA-buffer growth/shrinkage, not a direct
            # measurement of the acoustic DAC clock. Positive means buffer growth.
            member.drift_estimated_ppm = slope / PCM_RATE * 1_000_000.0

    def _latest_drift_spread_ms(self) -> float | None:
        delays = []
        for member in self.ready_members:
            health = member.last_receiver_health or {}
            delay = health.get("alsa_delay_frames")
            if isinstance(delay, int) and not health.get("stale"):
                delays.append(delay)
        if len(delays) < 2:
            return None
        return round((max(delays) - min(delays)) * 1000 / PCM_RATE, 3)

    def _maybe_log_drift_summary(self, sample_now: float) -> None:
        """Emit one compact, visible diagnostic line for all aligned hubs."""
        if not DRIFT_DIAGNOSTICS_ENABLED:
            return
        if (
            self._last_drift_summary_monotonic
            and sample_now - self._last_drift_summary_monotonic
            < DRIFT_DIAGNOSTICS_LOG_INTERVAL_SECONDS
        ):
            return

        parts: list[str] = []
        for member in sorted(self.ready_members, key=lambda item: item.diagnostic_name.lower()):
            if member.drift_baseline_frames is None:
                continue
            health = member.last_receiver_health or {}
            delay = health.get("alsa_delay_frames")
            if not isinstance(delay, int):
                continue
            delay_ms = delay * 1000 / PCM_RATE
            delta = member.drift_delta_ms
            trend = member.drift_ms_per_minute
            ppm = member.drift_estimated_ppm
            delta_text = "n/a" if delta is None else f"{delta:+.3f}ms"
            trend_text = "n/a" if trend is None else f"{trend:+.4f}ms/min"
            ppm_text = "n/a" if ppm is None else f"{ppm:+.2f}"
            shared_lag_ms = (
                None
                if member.shared_cursor is None
                else max(0, self._sequence - member.shared_cursor)
                * CHUNK_SECONDS
                * 1000
            )
            label = member.diagnostic_name
            parts.append(
                f"{label}:delay={delay_ms:.3f}ms,"
                f"delta={delta_text},trend={trend_text},ppm={ppm_text},"
                f"shared_lag={'n/a' if shared_lag_ms is None else f'{shared_lag_ms:.0f}ms'},"
                f"cursor={member.shared_cursor},n={len(member.drift_samples)}"
            )

        if not parts:
            return
        self._last_drift_summary_monotonic = sample_now
        elapsed = (
            0.0
            if self._stream_started_monotonic is None
            else max(0.0, sample_now - self._stream_started_monotonic)
        )
        spread = self._latest_drift_spread_ms()
        shared_lags_ms = [
            max(0, self._sequence - member.shared_cursor) * CHUNK_SECONDS * 1000
            for member in self.ready_members
            if member.shared_cursor is not None
        ]
        shared_lag_spread_ms = (
            None
            if len(shared_lags_ms) < 2
            else max(shared_lags_ms) - min(shared_lags_ms)
        )
        _LOGGER.debug(
            "M1S GROUP DRIFT DIAGNOSTIC elapsed_s=%.1f alsa_spread_ms=%s "
            "shared_lag_spread_ms=%s shared_sequence=%s | %s | action=measure_only",
            elapsed,
            "n/a" if spread is None else f"{spread:.3f}",
            (
                "n/a"
                if shared_lag_spread_ms is None
                else f"{shared_lag_spread_ms:.3f}"
            ),
            self._sequence,
            " | ".join(parts),
        )

    async def _probe_group_receiver_health(self, member: GroupMember) -> None:
        current = asyncio.current_task()
        generation = member.generation
        try:
            if not member.ready_for_fanout or member.writer is None:
                return
            health = await self._read_group_receiver_health(member)
            if generation != member.generation or not member.ready_for_fanout:
                return
            sample_now = time.monotonic()
            health["sample_monotonic"] = sample_now
            member.last_receiver_health = health
            delay = health.get("alsa_delay_frames")
            valid_alsa_sample = any(
                isinstance(health.get(key), int)
                for key in (
                    "alsa_delay_frames",
                    "alsa_avail_frames",
                    "alsa_buffer_frames",
                )
            )
            if not health.get("stale") and valid_alsa_sample:
                member.stale_health_samples = 0
                member.last_stale_reason = None
            if isinstance(delay, int) and not health.get("stale"):
                if member.adaptive_delay_ema is None:
                    member.adaptive_delay_ema = float(delay)
                else:
                    member.adaptive_delay_ema = (
                        (1.0 - ADAPTIVE_SYNC_DELAY_EMA_ALPHA)
                        * member.adaptive_delay_ema
                        + ADAPTIVE_SYNC_DELAY_EMA_ALPHA * float(delay)
                    )
                member.adaptive_health_monotonic = sample_now
                self._record_member_drift_sample(member, sample_now, delay)
                self._maybe_log_drift_summary(sample_now)
            if health.get("stale") and member.ready_for_fanout and member.writer is not None:
                reason = str(health.get("reason") or "receiver_stale")
                member.stale_health_samples += 1
                member.last_stale_reason = reason
                health["stale_confirmation"] = member.stale_health_samples
                hard_fault_confirmed = (
                    decide_group_sync_recovery(
                        stale_samples=member.stale_health_samples
                    ).requires_member_isolation
                    and not member.detaching
                )
                action = (
                    "isolate_member_keep_group_clock"
                    if hard_fault_confirmed
                    else "await_confirmation"
                )
                _LOGGER.warning(
                    "M1S group ALSA underrun/stale receiver detected member=%s "
                    "cause=%s state=%s delay_frames=%s avail_frames=%s "
                    "buffer_frames=%s confirmation=%s/%s action=%s",
                    member.diagnostic_name,
                    reason,
                    health.get("alsa_state"),
                    health.get("alsa_delay_frames"),
                    health.get("alsa_avail_frames"),
                    health.get("alsa_buffer_frames"),
                    member.stale_health_samples,
                    GROUP_RECEIVER_STALE_CONFIRMATIONS,
                    action,
                )
                if hard_fault_confirmed:
                    self._schedule_isolate_member(
                        member,
                        reason=(
                            "confirmed stale ALSA receiver: "
                            f"{reason} ({member.stale_health_samples} samples)"
                        ),
                    )
            elif not health.get("stale"):
                health["stale_confirmation"] = member.stale_health_samples
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.debug(
                "M1S group receiver health check failed member=%s error=%s",
                member.diagnostic_name,
                err,
            )
        finally:
            if member.receiver_health_task is current:
                member.receiver_health_task = None

    def _ensure_reconcile_task(self) -> None:
        if self._shutting_down:
            return
        if self.reconcile_task is None or self.reconcile_task.done():
            self.reconcile_task = self.hass.async_create_background_task(
                self._reconcile_loop(), "aqara_m1s_group_reconcile"
            )

    async def _reconcile_loop(self) -> None:
        """Isolate faults; stage returning receivers for the common barrier."""
        try:
            while self.desired_playing and not self._shutting_down:
                await asyncio.sleep(RECONCILE_SECONDS)
                if not self.desired_playing:
                    return

                now = time.monotonic()
                if self._cohort_realigning:
                    continue
                for member in self.ready_members:
                    if (
                        member.aligned_since_monotonic is not None
                        and now - member.aligned_since_monotonic >= MEMBER_STABLE_RESET_SECONDS
                        and member.prepare_failures > 0
                    ):
                        self._set_member_retry(member, failed=False)
                        member.last_error = None
                for member in self.members.values():
                    online = self._member_online(member)
                    if member.was_online is None:
                        member.was_online = online
                        member.online_since_monotonic = now if online else None
                    elif online and not member.was_online:
                        member.was_online = True
                        member.online_since_monotonic = now
                        if member.ready_for_fanout and member.writer is not None and not member.detaching:
                            # The RT2 socket survived an HA polling gap.
                            continue
                        member.last_prepare_attempt_monotonic = 0.0
                        member.prepare_failures = 0
                        member.next_prepare_monotonic = 0.0
                        member.state = "waiting_for_sync"
                        _LOGGER.info(
                            "M1S group member back online; short stabilization before "
                            "late clock join: %s",
                            member.diagnostic_name,
                        )
                    elif not online and member.was_online:
                        member.was_online = False
                        member.online_since_monotonic = None

                # TCP backlog is not a measurement of acoustic position. Keep a
                # healthy receiver while it has a safe reserve. Recheck each pass.
                for member in list(self.ready_members):
                    if member.shared_cursor is None:
                        continue
                    if self.rt_enabled and member.rt_link and not self.rt_finishing:
                        member.rt_link.sample_if_due(self.hass)
                    lag_seconds = max(
                        0, self._transport_released_sequence - member.shared_cursor
                    ) * CHUNK_SECONDS
                    decision = decide_group_sync_recovery(
                        shared_lag_ms=int(lag_seconds * 1000)
                    )
                    if not decision.requires_member_isolation:
                        continue
                    budget_ms = self._rt2_recovery_ms(member)
                    if budget_ms > 0:
                        member.rt_buffer_deferrals += 1
                        _LOGGER.info(
                            "RT2 buffered lag member=%s lag_ms=%s budget_ms=%s action=keep_receiver",
                            member.diagnostic_name, round(lag_seconds * 1000), budget_ms,
                        )
                        continue
                    self._schedule_isolate_member(
                        member,
                        reason=(
                            f"shared PCM cursor lag {int(lag_seconds * 1000)} ms "
                            f"exceeded {int(GROUP_HARD_SYNC_LOSS_SECONDS * 1000)} ms "
                            f"RT2 recovery budget={budget_ms} ms"
                        ),
                    )
                    # Bound recovery work to one affected receiver per pass.
                    break

                # FIN_WAIT alone remains diagnostic. Three consecutive stale/XRUN
                # samples quarantine only the affected receiver.
                for member in list(self.ready_members):
                    task = member.receiver_health_task
                    if task is not None and task.done():
                        member.receiver_health_task = None
                        task = None
                    if (
                        task is None
                        and now - member.last_health_probe_monotonic
                        >= GROUP_RECEIVER_HEALTH_INTERVAL_SECONDS
                    ):
                        member.last_health_probe_monotonic = now
                        member.receiver_health_task = (
                            self.hass.async_create_background_task(
                                self._probe_group_receiver_health(member),
                                f"aqara_m1s_group_receiver_health_{member.entry_id}",
                            )
                        )

                # Keep old adaptive-control diagnostics inert. v0.20.4 never
                # changes member rates or resamples a hub independently.
                self._update_adaptive_sync_rates()

                # Remove ineligible members independently.
                for member in list(self.members.values()):
                    if member.writer is not None and not self._eligible(member):
                        # Only a failed coordinator poll can be deferred. Explicit
                        # exclusion, sound playback and individual use take priority.
                        if (not self.rt_finishing and member.selected
                                and member.entry_id not in self.individual_intent
                                and member.entry_id not in self.sound_intent
                                and not self._member_online(member)
                                and self._rt2_recovery_ms(member, "offline") > 0):
                            member.rt_buffer_deferrals += 1
                            continue
                        self._schedule_isolate_member(
                            member, reason="member no longer eligible"
                        )

                missing = [
                    member
                    for member in self.members.values()
                    if member.writer is None
                    and member.prepare_task is None
                    and self._eligible(member)
                    and not member.detaching
                ]
                due = [
                    member
                    for member in missing
                    if (
                        member.online_since_monotonic is None
                        or now - member.online_since_monotonic >= RETURN_STABILIZE_SECONDS
                    )
                    and now >= member.next_prepare_monotonic
                ]
                for member in due:
                    self._schedule_member_prepare(
                        member, initial=not self.ffmpeg_running
                    )

                # Normal playback may start as soon as any prepared receiver exists.
                # Startup/restored playback is stricter: wait until Home Assistant
                # has loaded the enabled audio routers, membership selection has
                # settled, and every selected hub is online with receiver 12347 open.
                # Prefer the full cohort, but do not let one offline hub block a
                # restored station forever. After the bounded startup window, begin
                # with the available receivers and let the others join later.
                if not self.ffmpeg_running and self.active_members and self.media_url:
                    startup_cohort_ready = (
                        self._startup_membership_settled()
                        and self._startup_cohort_receivers_ready()
                    )
                    startup_ready = (
                        not self._startup_restore_pending
                        or startup_cohort_ready
                        or self._startup_restore_timed_out()
                    )
                    if startup_ready:
                        async with self._lock:
                            startup_cohort_ready = (
                                self._startup_membership_settled()
                                and self._startup_cohort_receivers_ready()
                            )
                            startup_timeout_fallback = (
                                self._startup_restore_pending
                                and self._startup_restore_timed_out()
                                and not startup_cohort_ready
                            )
                            startup_ready = (
                                not self._startup_restore_pending
                                or startup_cohort_ready
                                or startup_timeout_fallback
                            )
                            if (
                                self.desired_playing
                                and not self.ffmpeg_running
                                and self.active_members
                                and self.media_url
                                and startup_ready
                            ):
                                if startup_timeout_fallback:
                                    missing = [
                                        member.diagnostic_name
                                        for member in self._startup_selected_members()
                                        if (
                                            not self._member_online(member)
                                            or member.writer is None
                                            or member.detaching
                                        )
                                    ]
                                    if not self._startup_membership_settled():
                                        missing.append("membership_not_settled")
                                    self._startup_restore_fallback_reason = (
                                        "timeout_partial_cohort:"
                                        + (",".join(missing) or "unknown")
                                    )
                                    _LOGGER.warning(
                                        "M1S group restored PLAY startup wait expired; "
                                        "starting available cohort=%s missing=%s "
                                        "max_wait_seconds=%s action=partial_start_late_join",
                                        [
                                            member.diagnostic_name
                                            for member in self.active_members
                                        ],
                                        missing,
                                        STARTUP_RESTORE_MAX_WAIT_SECONDS,
                                    )
                                await self._start_ffmpeg_locked()
                                if self._startup_restore_pending:
                                    self._startup_restore_pending = False
                                    self._startup_restore_deadline_monotonic = None
                                    self._startup_restore_intent_generation = None
                                    _LOGGER.debug(
                                        "M1S group restored PLAY started mode=%s members=%s",
                                        (
                                            "timeout_partial_cohort"
                                            if startup_timeout_fallback
                                            else "complete_cohort"
                                        ),
                                        [
                                            member.diagnostic_name
                                            for member in self._startup_selected_members()
                                        ],
                                    )

                for member in self.members.values():
                    if member.writer is None and member.prepare_task is None:
                        member.state = self._idle_member_state(member)
                self._signal_update()
        except asyncio.CancelledError:
            raise
        finally:
            if self.reconcile_task is asyncio.current_task():
                self.reconcile_task = None

    def _schedule_full_resync(self, reason: str) -> None:
        """Legacy compatibility hook.  Member faults never restart the group."""
        _LOGGER.warning(
            "M1S group ignored legacy full-resync request reason=%s; "
            "receiver isolation policy is active",
            reason,
        )

    async def _pcm_health_watch(
        self, process: asyncio.subprocess.Process, generation: int
    ) -> None:
        """Treat PCM progress, not merely a live FFmpeg PID, as stream health."""
        try:
            while generation == self._generation and self.desired_playing:
                await asyncio.sleep(PCM_HEALTH_CHECK_SECONDS)
                if (
                    generation != self._generation
                    or self.ffmpeg is not process
                    or not self.desired_playing
                ):
                    return
                now = time.monotonic()
                if (
                    self._stream_started_monotonic is not None
                    and now - self._stream_started_monotonic < PCM_START_GRACE_SECONDS
                ):
                    continue
                pcm_age = (
                    None
                    if self._last_pcm_monotonic is None
                    else now - self._last_pcm_monotonic
                )
                if pcm_age is None or pcm_age >= PCM_STALL_TIMEOUT:
                    if self._cohort_realigning:
                        continue
                    age_text = "never" if pcm_age is None else f"{pcm_age:.1f}s"
                    self._last_failure = f"pcm_stall:{age_text}"
                    _LOGGER.warning(
                        "M1S group PCM stalled while FFmpeg pid=%s is still alive; "
                        "forcing full restart (last PCM=%s)",
                        process.pid,
                        age_text,
                    )
                    async with self._lock:
                        if (
                            generation == self._generation
                            and self.ffmpeg is process
                            and self.desired_playing
                        ):
                            await self._restart_stream_locked(reason="pcm_stall")
                    self._ensure_reconcile_task()
                    self._signal_update()
                    return
        except asyncio.CancelledError:
            raise
        except Exception as err:
            self._last_failure = str(err)
            _LOGGER.warning("M1S group PCM health watchdog failed: %s", err)
            self._schedule_watchdog_restart()

    def _schedule_watchdog_restart(self) -> None:
        if self._shutting_down or not self.desired_playing or not self.media_url:
            return
        if self.watchdog_task and not self.watchdog_task.done():
            return
        if self._watchdog_attempts >= WATCHDOG_MAX_RESTARTS:
            self._schedule_slow_retry()
            return
        self.watchdog_task = self.hass.async_create_background_task(
            self._watchdog_restart(), "aqara_m1s_group_watchdog"
        )

    async def _watchdog_restart(self) -> None:
        try:
            await asyncio.sleep(WATCHDOG_RESTART_DELAY)
            if not self.desired_playing or self.ffmpeg_running or not self.media_url:
                return
            self._watchdog_attempts += 1
            _LOGGER.warning(
                "M1S group watchdog restart %s/%s last_failure=%s",
                self._watchdog_attempts,
                WATCHDOG_MAX_RESTARTS,
                self._last_failure or "unknown",
            )
            async with self._lock:
                await self._restart_stream_locked(reason="watchdog")
            self._ensure_reconcile_task()
            await asyncio.sleep(0.5)
            if self.desired_playing and not self.ffmpeg_running:
                self.watchdog_task = None
                self._schedule_watchdog_restart()
                return
        except asyncio.CancelledError:
            raise
        except Exception as err:
            self._last_failure = str(err)
            _LOGGER.warning("M1S group watchdog restart failed: %s", err)
            self.watchdog_task = None
            self._schedule_watchdog_restart()
        finally:
            if self.watchdog_task is asyncio.current_task():
                self.watchdog_task = None

    def _schedule_slow_retry(self) -> None:
        if self.slow_retry_task and not self.slow_retry_task.done():
            return
        self.slow_retry_task = self.hass.async_create_background_task(
            self._slow_retry(), "aqara_m1s_group_slow_retry"
        )

    async def _slow_retry(self) -> None:
        try:
            await asyncio.sleep(WATCHDOG_SLOW_RETRY_DELAY)
            if not self.desired_playing or self.ffmpeg_running or not self.media_url:
                return
            self._watchdog_attempts = 0
            async with self._lock:
                await self._restart_stream_locked(reason="slow_retry")
            self._ensure_reconcile_task()
            await asyncio.sleep(0.5)
            if self.desired_playing and not self.ffmpeg_running:
                self.slow_retry_task = None
                self._schedule_slow_retry()
                return
        except asyncio.CancelledError:
            raise
        except Exception as err:
            self._last_failure = str(err)
            self.slow_retry_task = None
            self._schedule_slow_retry()
        finally:
            if self.slow_retry_task is asyncio.current_task():
                self.slow_retry_task = None

    async def _stable_watch(
        self, process: asyncio.subprocess.Process, generation: int
    ) -> None:
        try:
            await asyncio.sleep(WATCHDOG_STABLE_SECONDS)
            now = time.monotonic()
            pcm_recent = (
                self._last_pcm_monotonic is not None
                and now - self._last_pcm_monotonic < PCM_HEALTH_CHECK_SECONDS * 2
            )
            if (
                generation == self._generation
                and self.ffmpeg is process
                and process.returncode is None
                and pcm_recent
                and bool(self.active_members)
            ):
                self._watchdog_attempts = 0
                self._last_failure = None
                if self.slow_retry_task:
                    await self._cancel_task(self.slow_retry_task)
                    self.slow_retry_task = None
                self._signal_update()
        except asyncio.CancelledError:
            raise

    async def _cancel_background_recovery(self) -> None:
        current = asyncio.current_task()
        for attr in (
            "reconcile_task",
            "watchdog_task",
            "slow_retry_task",
            "periodic_receiver_resync_task",
        ):
            task = getattr(self, attr)
            setattr(self, attr, None)
            if task and task is not current:
                await self._cancel_task(task)

    @staticmethod
    async def _cancel_task(task: asyncio.Task | None) -> None:
        if task is None or task is asyncio.current_task():
            return
        if not task.done():
            task.cancel()
        try:
            await asyncio.wait_for(task, timeout=TASK_CANCEL_TIMEOUT)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass

    @staticmethod
    def _safe_media_for_log(media_url: str | None) -> str:
        if not media_url:
            return "<none>"
        try:
            parts = urlsplit(media_url)
            host = parts.hostname or ""
            if parts.port:
                host = f"{host}:{parts.port}"
            return urlunsplit((parts.scheme, host, parts.path, "", ""))
        except Exception:
            return "<unparseable>"


class AqaraM1SMediaGroup(MediaPlayerEntity, RestoreEntity):
    """Single group entity backed by one HA-clocked multi-room PCM timeline."""

    _attr_name = "M1S Media Group"
    _attr_unique_id = "aqara_m1s_media_group"
    # Recorder filters these keys before its 16 KiB check. Keep all live
    # attributes for dashboards, automation templates and troubleshooting.
    # Source, resume intent, mute, gain and membership stay in history.
    _unrecorded_attributes = frozenset({
        "member_diagnostics_by_entry_id", "member_receiver_health",
        "member_stale_health_samples", "member_shared_lag_ms",
        "member_lag_age_seconds", "member_retry_backoff_seconds",
        "member_prepare_failures", "member_last_error",
        "member_local_volume_levels", "member_local_volume_errors",
        "group_offset_ms", "join_at_timestamp_seconds", "rt_install_errors",
        "rt2_buffer_ms", "rt2_remaining_ms", "rt2_sample_age_ms",
        "rt2_last_recovery", "rt2_buffer_deferrals", "rt2_extra_sent_ms",
        "adaptive_member_rate", "adaptive_member_error_ms",
        "adaptive_member_corrections", "drift_member_delay_ms",
        "drift_member_delta_from_baseline_ms", "drift_member_trend_ms_per_minute",
        "drift_member_estimated_ppm", "drift_member_samples",
        "drift_latest_alsa_delay_spread_ms", "receiver_timing_change_spread_ms",
        "stream_sequence", "stream_timestamp_seconds", "tcp_batch_pending_periods",
        "shared_fanout_oldest_sequence", "shared_fanout_newest_sequence",
        "shared_fanout_buffer_depth_ms", "source_buffer_ms", "source_buffer_limit_ms",
        "pcm_age_seconds", "last_manual_resync_age_seconds",
        "last_receiver_resync_age_seconds", "startup_restore_remaining_seconds",
    })
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_should_poll = False
    _attr_volume_step = 0.0001
    _attr_supported_features = (
        MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.TURN_OFF
    )

    def __init__(self, hass: HomeAssistant, manager: AqaraM1SMediaGroupManager) -> None:
        self.hass = hass
        self.manager = manager
        self.manager.entity = self
        self._attr_state = MediaPlayerState.IDLE
        self._attr_volume_level = manager.volume
        self._attr_is_volume_muted = manager.muted
        self._attr_media_content_type = MediaType.MUSIC
        self._resume_task: asyncio.Task | None = None

    @property
    def state(self) -> MediaPlayerState:
        return self.manager.group_state()

    @property
    def volume_level(self) -> float:
        return self.manager.volume

    @property
    def is_volume_muted(self) -> bool:
        return self.manager.muted

    @property
    def media_content_id(self) -> str | None:
        return self.manager.media_id

    @property
    def media_content_type(self) -> str:
        return self.manager.media_type

    @property
    def media_title(self) -> str | None:
        return self.manager.track_title or self.manager.media_title

    @property
    def media_artist(self) -> str | None:
        return self.manager.track_artist

    @property
    def media_channel(self) -> str | None:
        # Keep the existing Radio Browser/Media Source/extra.title resolution.
        title = self.manager.media_title
        if title and title != "M1S group stream":
            return title
        return self.manager.icy_station

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            **self.manager.attributes(),
            "last_media_id": self.manager.media_id,
            "last_media_type": self.manager.media_type,
            "last_media_title": self.manager.media_title,
            "volume_level": self.manager.volume,
            "is_volume_muted": self.manager.muted,
            "resume_after_restart": self.manager.desired_playing,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            attrs = last.attributes
            self.manager.media_id = attrs.get("last_media_id") or attrs.get("media_content_id")
            self.manager.media_type = attrs.get("last_media_type") or MediaType.MUSIC
            self.manager.media_title = attrs.get("last_media_title") or attrs.get("media_title")
            with suppress(TypeError, ValueError):
                self.manager.volume = self.manager.normalize_volume(
                    float(attrs.get("volume_level", 0.05))
                )
            self.manager.muted = bool(attrs.get("is_volume_muted", False))
            self.manager.desired_playing = bool(
                attrs.get("resume_after_restart", last.state in (MediaPlayerState.PLAYING, MediaPlayerState.BUFFERING))
            )
            if self.manager.media_id and not media_source.is_media_source_id(self.manager.media_id):
                self.manager.media_url = async_process_play_media_url(
                    self.hass, self.manager.media_id, allow_relative_url=False
                )
            if self.manager.desired_playing and self.manager.media_id:
                # Arm the gate immediately. Member switches restore independently
                # and may start the reconcile loop before the delayed resume task.
                # Without this early gate a single fast hub could start the source
                # before the rest of the cohort has loaded.
                self.manager.arm_startup_restore()
                self._resume_task = self.hass.async_create_background_task(
                    self._restore_after_startup(), "aqara_m1s_group_restore"
                )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, media_group_signal(), self._handle_group_update
            )
        )

    def _handle_group_update(self) -> None:
        self.schedule_update_ha_state()

    async def _async_resolve_media_title(
        self,
        media_id: str,
        resolved: Any | None,
    ) -> str | None:
        for candidate in (
            getattr(resolved, "title", None),
            getattr(resolved, "name", None),
        ):
            title = self._clean_media_title(candidate)
            if title:
                return title

        title = await self._async_radio_browser_title(media_id, resolved)
        if title:
            return title

        if not media_source.is_media_source_id(media_id):
            return None

        try:
            browse = await media_source.async_browse_media(
                self.hass,
                media_id,
                content_filter=lambda item: str(
                    getattr(item, "media_content_type", "")
                ).startswith("audio/"),
            )
        except Exception:
            return None

        return self._clean_media_title(getattr(browse, "title", None))

    async def _async_radio_browser_title(
        self,
        media_id: str,
        resolved: Any | None,
    ) -> str | None:
        station_uuid = self._radio_browser_uuid(media_id)
        if station_uuid:
            title = await self._async_radio_browser_lookup(
                f"{RADIO_BROWSER_API_BASE}/byuuid/{quote(station_uuid, safe='')}"
            )
            if title:
                return title

        resolved_url = self._clean_media_title(getattr(resolved, "url", None))
        if not resolved_url:
            return None

        return await self._async_radio_browser_lookup(
            f"{RADIO_BROWSER_API_BASE}/byurl?url={quote(resolved_url, safe='')}"
        )

    async def _async_radio_browser_lookup(self, url: str) -> str | None:
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(url, timeout=5) as response:
                if response.status != 200:
                    return None
                payload = await response.json(content_type=None)
        except Exception:
            return None

        if not isinstance(payload, list) or not payload:
            return None
        first = payload[0]
        if not isinstance(first, dict):
            return None
        return self._clean_media_title(first.get("name"))

    @staticmethod
    def _radio_browser_uuid(media_id: str) -> str | None:
        if not isinstance(media_id, str):
            return None
        if not media_id.startswith(RADIO_BROWSER_MEDIA_PREFIX):
            return None
        station_uuid = media_id.removeprefix(RADIO_BROWSER_MEDIA_PREFIX).split("/", 1)[0]
        return station_uuid or None

    @staticmethod
    def _clean_media_title(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        title = value.strip()
        if title.casefold() == "radio browser":
            return None
        return title or None

    @staticmethod
    def _group_media_title(title: str | None) -> str:
        return AqaraM1SMediaGroup._clean_media_title(title) or "M1S group stream"

    async def _restore_after_startup(self) -> None:
        try:
            await asyncio.sleep(15.0)
            intent_generation = (
                self.manager._startup_restore_intent_generation
            )
            if intent_generation is None:
                return
            if not self.manager.media_intent_is_current(intent_generation):
                self.manager._discard_superseded_media_intent(
                    intent_generation, "startup_restore_delay"
                )
                return
            if not self.manager.desired_playing or not self.manager.media_id:
                return
            if media_source.is_media_source_id(self.manager.media_id):
                resolved = await media_source.async_resolve_media(
                    self.hass, self.manager.media_id, self.entity_id
                )
                if not self.manager.media_intent_is_current(intent_generation):
                    self.manager._discard_superseded_media_intent(
                        intent_generation, "startup_restore_resolve"
                    )
                    return
                self.manager.media_url = async_process_play_media_url(
                    self.hass, resolved.url, allow_relative_url=False
                )
            if self.manager.media_url:
                await self.manager.async_resume_after_startup(
                    intent_generation=intent_generation
                )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.warning("Could not restore M1S media group: %s", err)
            self.manager._schedule_watchdog_restart()

    async def async_will_remove_from_hass(self) -> None:
        if self._resume_task:
            await self.manager._cancel_task(self._resume_task)
            self._resume_task = None
        self.manager.media_entity_added = False
        if self.manager.entity is self:
            self.manager.entity = None
        await super().async_will_remove_from_hass()

    async def async_browse_media(
        self, media_content_type: str | None = None, media_content_id: str | None = None
    ):
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )

    async def async_play_media(self, media_type: str, media_id: str, **kwargs: Any) -> None:
        intent_generation = self.manager.next_media_intent("play_media")
        original = media_id
        resolved_id = media_id
        resolved = None
        if media_source.is_media_source_id(media_id):
            resolved = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            resolved_id = resolved.url
        url = async_process_play_media_url(
            self.hass, resolved_id, allow_relative_url=False
        )
        extra = kwargs.get("extra") or {}
        title = extra.get("title") if isinstance(extra, dict) else None
        if not self._clean_media_title(title):
            title = await self._async_resolve_media_title(original, resolved)
        await self.manager.async_start(
            url,
            original,
            media_type or MediaType.MUSIC,
            self._group_media_title(title),
            intent_generation=intent_generation,
        )
        self.async_write_ha_state()

    async def async_media_play(self) -> None:
        intent_generation = self.manager.next_media_intent("media_play")
        if not self.manager.media_id:
            return
        if media_source.is_media_source_id(self.manager.media_id):
            resolved = await media_source.async_resolve_media(
                self.hass, self.manager.media_id, self.entity_id
            )
            self.manager.media_url = async_process_play_media_url(
                self.hass, resolved.url, allow_relative_url=False
            )
        await self.manager.async_resume(
            intent_generation=intent_generation
        )
        self.async_write_ha_state()

    async def async_media_stop(self) -> None:
        await self.manager.async_stop(clear_intent=True)
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        # Power/Off is the emergency-safe group-only reset path.
        await self.manager.async_force_reset(reason="user_turn_off")
        self.async_write_ha_state()

    async def async_set_volume_level(self, volume: float) -> None:
        await self.manager.async_set_volume(volume)
        self.async_write_ha_state()

    async def async_volume_up(self) -> None:
        current = self.manager.volume
        await self.async_set_volume_level(current + 0.0001)

    async def async_volume_down(self) -> None:
        current = self.manager.volume
        await self.async_set_volume_level(current - 0.0001)

    async def async_mute_volume(self, mute: bool) -> None:
        await self.manager.async_set_muted(mute)
        self.async_write_ha_state()
