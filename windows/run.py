from pathlib import Path
import logging
import logging.handlers
import sys
import os
root=Path(__file__).resolve().parents[1]
os.chdir(root)
os.environ["WORKBENCH_NATIVE_CHROME"]="1"
sys.path.insert(0,str(root))
if not (root/'.env').is_file():
    raise SystemExit('Run setup first')
from backend.database import SessionLocal
from backend.models import User
from backend.config import settings
import uvicorn
logs=root/'data'/'logs'
logs.mkdir(exist_ok=True)
handler=logging.handlers.RotatingFileHandler(logs/'server.log',maxBytes=2_000_000,backupCount=4,encoding='utf8')
logging.basicConfig(level=logging.INFO,handlers=[handler],format='%(asctime)s %(levelname)s %(name)s %(message)s')
try:
    with SessionLocal() as db:
        if not db.query(User).filter_by(username=settings.ADMIN_USERNAME,is_active=True).first():
            raise RuntimeError('Setup incomplete or administrator disabled')
    uvicorn.run('backend.main:app',host='127.0.0.1',port=8000,workers=1,proxy_headers=False,access_log=False,log_config=None)
except Exception:
    logging.exception('Server stopped')
    raise
