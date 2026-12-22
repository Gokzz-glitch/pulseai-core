"""Optional, publish-only link to a Firebase Realtime Database.

It writes consented result summaries (see privacy.PrivacyService.firebase_publish_allowed) and reads
nothing back: the old `sensors/esp32/bpm` listener built alert-style text from an unvalidated remote
number and was removed (GAP-16, HAZ-056).
"""
import logging
import os

try:
    import firebase_admin # pyre-ignore[21]
    from firebase_admin import credentials, db # pyre-ignore[21]
    FIREBASE_AVAILABLE = True
except ImportError:
    FIREBASE_AVAILABLE = False

logger = logging.getLogger(__name__)

class FirebaseService:
    def __init__(self, key_path: str, db_url: str):
        self.key_path = key_path
        self.db_url = db_url
        self.app = None

    def start(self):
        """Opens the Firebase Realtime Database connection used for publishing."""
        if not FIREBASE_AVAILABLE:
            logger.warning("⚠️ Firebase Admin SDK not installed. Skipping Firebase integration.")
            return

        if not os.path.exists(self.key_path):
            logger.error(f"❌ AUTH ERROR: Firebase key not found at {self.key_path}")
            return

        try:
            cred = credentials.Certificate(self.key_path)
            self.app = firebase_admin.initialize_app(cred, {
                'databaseURL': self.db_url
            })
            logger.info("✅ Secure Firebase Cloud Connection Established!")
        except Exception as e:
            logger.error(f"❌ Firebase Auth/Init Error: {e}")

    def stop(self):
        """Closes the Firebase connection."""
        if not FIREBASE_AVAILABLE:
            return
        if self.app:
            firebase_admin.delete_app(self.app)
        logger.info("🛑 Firebase Service offline.")

    def push_prediction_event(self, payload: dict):
        """Push latest backend prediction summary to Firebase for dashboarding."""
        if not FIREBASE_AVAILABLE or not self.app:
            return
        try:
            ref = db.reference("pulseai/backend/latest_prediction")
            ref.set(payload)

            hist_ref = db.reference("pulseai/backend/prediction_history")
            hist_ref.push(payload)
        except Exception as exc:
            logger.warning(f"Firebase prediction publish failed: {exc}")

    def push_benchmark_report(self, report: dict):
        """Publish benchmark report snapshot to Firebase."""
        if not FIREBASE_AVAILABLE or not self.app:
            return
        try:
            ref = db.reference("pulseai/backend/latest_benchmark")
            ref.set(report)
        except Exception as exc:
            logger.warning(f"Firebase benchmark publish failed: {exc}")
