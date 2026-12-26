"""
Shared helper for sending an iMessage to Cameron via osascript on the
self-hosted macOS Actions runner.

Extracted from what used to be three near-identical inline Python blocks
spread across imessage_notifications.yml and test_imessage.yml. Usage:

    python3 "Utilities/Scheduling/Event Data/send_imessage.py" "message text"

The number comes from team_contacts.py and is never printed: the run logs are public.
"""
import os
import sys
import subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import team_contacts  # noqa: E402


def send_imessage(message):
    cameron_phone = team_contacts.phones().get("Cameron")
    if not cameron_phone:
        print("Could not find Cameron phone number.")
        sys.exit(1)

    print("Sending to Cameron via osascript...")
    escaped_message = message.replace("\\", "\\\\").replace('"', '\\"')
    applescript = f"""
    tell application "Messages"
        set targetService to 1st service whose service type = iMessage
        set targetBuddy to buddy "{cameron_phone}" of targetService
        send "{escaped_message}" to targetBuddy
    end tell
    """
    subprocess.run(["osascript", "-e", applescript], check=True, capture_output=True, text=True, timeout=60)
    print("Successfully sent iMessage via osascript.")


if __name__ == "__main__":
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print("Usage: send_imessage.py <message>")
        sys.exit(1)

    try:
        send_imessage(sys.argv[1])
    except Exception as e:
        detail = getattr(e, "stderr", "") or (type(e).__name__ if isinstance(e, subprocess.SubprocessError) else e)
        try:
            detail = team_contacts.scrub(detail)
        except RuntimeError:
            pass
        print(f"Error sending iMessage: {detail}")
        sys.exit(1)
