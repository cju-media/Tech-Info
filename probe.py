import os, subprocess
def run(cmd):
    try: return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10).stdout.strip() or "(empty)"
    except subprocess.TimeoutExpired: return "(timed out)"
H=os.path.expanduser("~"); C="/Users/soundteam/Documents/Tech-Info"
print("user:", run("whoami"), "| home:", H)
print("agents installed:", run("ls ~/Library/LaunchAgents | grep fccla"))
print("agents loaded:", run("launchctl list | grep fccla"))
print("clone:", os.path.isdir(C+"/.git"), run(f"git -C '{C}' log -1 --format='%h %ci %s'"))
print("clone branch:", run(f"git -C '{C}' rev-parse --abbrev-ref HEAD"))
print("dispatcher:", os.path.exists(C+"/Utilities/Scheduling/launchd/dispatch_workflow.py"))
print("token file:", os.path.getsize(H+"/.config/fccla/dispatch-token") > 0 if os.path.exists(H+"/.config/fccla/dispatch-token") else False)
print("service-titles log:", run("tail -2 ~/Library/Logs/fccla-service-titles.log"))
print("who pulls the clone:", run("crontab -l 2>/dev/null | grep -i tech-info"), "|", run("grep -l 'git' ~/Library/LaunchAgents/*fccla* 2>/dev/null"))
