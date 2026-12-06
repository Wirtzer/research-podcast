"""Shared names and configuration for casting the two podcast speakers."""

VOICE_POOL = ("Zoey", "Juno", "Alba", "Easton")
RENDER_VOICES = (*VOICE_POOL, "Danny")
SPEAKER_SLOTS = ("speaker_one", "speaker_two")
SPEAKER_LABELS = ("Speaker One", "Speaker Two")


def validate_cast(value: object, *, archived: bool = False) -> dict[str, str]:
    if not isinstance(value, dict) or value.keys() != set(SPEAKER_SLOTS):
        raise ValueError("casting must specify speaker_one and speaker_two")
    one, two = (value[slot] for slot in SPEAKER_SLOTS)
    allowed = RENDER_VOICES if archived else VOICE_POOL
    if one not in allowed or two not in allowed:
        raise ValueError("speaker voices must be Zoey, Juno, Alba, or Easton")
    if one == two:
        raise ValueError("the two speakers must have distinct voices")
    return dict(zip(SPEAKER_SLOTS, (one, two)))


def voice_renderer_command(value: object) -> list[str]:
    if (not isinstance(value, list) or not value
            or any(not isinstance(arg, str) or not arg.strip() or "\0" in arg for arg in value)):
        raise ValueError("casting requires voice_renderer to be a nonempty command array")
    return value
