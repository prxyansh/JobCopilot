"""Resume tailoring, voice-matched cover note generation, and no-fabrication verification."""

from copilot.tailor.tailor import (
    FabricationError,
    TailoredPackage,
    TailoredResume,
    VoiceProfile,
    learn_voice_profile,
    load_voice_samples,
    tailor_application_package,
)
from copilot.tailor.verifier import VerificationResult, verify_no_fabrication

__all__ = [
    "FabricationError",
    "TailoredPackage",
    "TailoredResume",
    "VerificationResult",
    "VoiceProfile",
    "learn_voice_profile",
    "load_voice_samples",
    "tailor_application_package",
    "verify_no_fabrication",
]
