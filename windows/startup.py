from pathlib import Path
import subprocess,csv
from xml.sax.saxutils import escape
root=Path(__file__).resolve().parents[1]
exe=root/'.venv/Scripts/python.exe'
if not exe.exists() or not (root/'.env').exists():
    raise SystemExit('Run Setup.cmd first')
sid=next(csv.reader([subprocess.check_output(['whoami','/user','/fo','csv','/nh']).decode('mbcs',errors='replace').strip()]))[-1]
if not sid.startswith('S-1-'):raise SystemExit('Cannot determine account')
xml=f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
<Triggers><BootTrigger><Enabled>true</Enabled></BootTrigger></Triggers>
<Principals><Principal id="Operator"><UserId>{escape(sid)}</UserId><LogonType>Password</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable><ExecutionTimeLimit>PT0S</ExecutionTimeLimit><RestartOnFailure><Interval>PT2M</Interval><Count>5</Count></RestartOnFailure></Settings>
<Actions Context="Operator"><Exec><Command>{escape(str(exe))}</Command><Arguments>-X utf8 "{escape(str(root/'windows/run.py'))}"</Arguments><WorkingDirectory>{escape(str(root))}</WorkingDirectory></Exec></Actions>
</Task>"""
out=root/'windows/ShenglangCollector.xml'
out.write_text(xml,encoding='utf-16')
print('Import in Windows Task Scheduler:',out)
