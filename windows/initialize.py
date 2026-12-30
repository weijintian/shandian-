"""Initialize a new installation. Run on the server under its designated user."""
import getpass
import secrets
from pathlib import Path
import sys

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
env=root/'.env'
if not env.exists():
    with env.open('x',encoding='utf-8') as f:
        f.write('APP_ENV=production\nAPP_HOST=127.0.0.1\nSECRET_KEY='+secrets.token_urlsafe(48)+'\n')
        f.write('ADMIN_PASSWORD='+secrets.token_urlsafe(36)+'\nDOUYIN_WEBHOOK_TOKEN='+secrets.token_urlsafe(36)+'\n')
from backend.main import Base,engine,SessionLocal,User,settings,hash_password
Base.metadata.create_all(engine)
with SessionLocal() as db:
    if db.query(User).filter_by(username=settings.ADMIN_USERNAME).first():
        print('Existing administrator retained.')
    else:
        password=getpass.getpass('Set workbench admin password (12+ characters): ')
        if len(password)<12 or password!=getpass.getpass('Confirm password: '):
            raise SystemExit('Password too short or mismatch. Run setup again.')
        db.add(User(username=settings.ADMIN_USERNAME,display_name='门店管理员',
                    password_hash=hash_password(password),role='admin',is_active=True))
        db.commit()
        print('Administrator initialized.')
