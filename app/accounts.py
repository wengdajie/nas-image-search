"""Internal accounts, self-service registration and application-wide authorization."""
import hmac
import re
import secrets
import sqlite3
from collections import OrderedDict
from contextlib import closing
from datetime import timedelta
from threading import Lock
from time import monotonic

from flask import jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash


def bind_accounts(app, library):
    admin = app.config['ADMIN_USERNAME'].strip().casefold()
    password = app.config['ADMIN_PASSWORD']
    ready = bool(admin and password)
    app.config.update(SESSION_COOKIE_NAME='nas_workspace', SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Strict', PERMANENT_SESSION_LIFETIME=timedelta(hours=12))
    with closing(library.connect()) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS auth_secret (id INTEGER PRIMARY KEY, value BLOB NOT NULL)')
        db.execute('INSERT OR IGNORE INTO auth_secret VALUES (1,?)', (secrets.token_bytes(32),))
        seed = db.execute('SELECT value FROM auth_secret WHERE id=1').fetchone()[0]
        app.secret_key = hmac.digest(seed, (admin + '\0' + password).encode(), 'sha256')
        db.execute('CREATE TABLE IF NOT EXISTS members (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL)')
        db.execute("""CREATE TABLE IF NOT EXISTS member_access (
                      username TEXT PRIMARY KEY REFERENCES members(username), token TEXT NOT NULL,
                      disabled INTEGER NOT NULL DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS ai_library (
            username TEXT NOT NULL, asset TEXT REFERENCES assets(id) ON DELETE CASCADE,
            added INTEGER NOT NULL, PRIMARY KEY(username,asset))""")
    failures = OrderedDict()
    lock = Lock()

    @app.before_request
    def authorize():
        if session.get('role') == 'member' and (request.path == '/' or request.path.startswith('/api/')):
            with closing(library.connect()) as db:
                member = db.execute('''SELECT m.username, a.token, a.disabled FROM members m
                                    LEFT JOIN member_access a USING(username) WHERE m.username=?''',
                                    (session.get('user'),)).fetchone()
            if not member or member['disabled'] or member['token'] != session.get('member_token'):
                session.clear()
        if request.path == '/':
            if not session.get('role'):
                return app.send_static_file('login.html')
            return None
        if not request.path.startswith('/api/') or request.endpoint in ('account_login', 'account_register', 'account_info'):
            return None
        role = session.get('role')
        if not role or not ready:
            return jsonify(error='请先登录内部工作台'), 401
        changing = request.method not in ('GET', 'HEAD', 'OPTIONS')
        admin_only = (request.path.startswith('/api/admin/') or request.path == '/api/scan'
                      or (changing and request.path.startswith('/api/catalog/')))
        if admin_only and role != 'admin':
            return jsonify(error='此操作需要管理员权限'), 403
        # Search requests and multipart image queries only read the catalog.
        if changing and request.path not in ('/api/search', '/api/search/text'):
            token = request.headers.get('X-NAS-CSRF', '')
            if not hmac.compare_digest(token.encode(), session['nas_csrf'].encode()):
                return jsonify(error='会话校验失败，请刷新页面'), 403
        return None

    @app.get('/api/account')
    def account_info():
        return jsonify(user=session.get('user'), role=session.get('role'), csrf=session.get('nas_csrf'),
                       configured=ready, registration=ready)

    def credentials():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return None
        name, entered = data.get('username'), data.get('password')
        if not isinstance(name, str) or not isinstance(entered, str) or not entered:
            return None
        name = name.strip().casefold()
        if not 1 <= len(name) <= 64:
            return None
        return name, entered

    def attempt():
        key, now = request.remote_addr, monotonic()
        with lock:
            since, count = failures.get(key, (now, 0))
            if now - since >= 60:
                since, count = now, 0
            failures[key] = (since, count + 1)
            failures.move_to_end(key)
            if len(failures) > 2048:
                failures.popitem(last=False)
            return count < 15

    def sign_in(name, role, token=None):
        session.clear()
        session.permanent = True
        session.update(user=name, role=role, nas_csrf=secrets.token_urlsafe(32), member_token=token)
        return account_info()

    def create_member(values):
        if not values:
            return jsonify(error='请填写用户名和密码'), 400
        name, entered = values
        if not re.fullmatch(r'[\w.-]{1,64}', name):
            return jsonify(error='用户名可使用字母、汉字、数字及 ._-'), 400
        if name == admin:
            return jsonify(error='该账号不可用'), 409
        try:
            with closing(library.connect()) as db, db:
                db.execute('INSERT INTO members VALUES (?,?)', (name, generate_password_hash(entered)))
        except sqlite3.IntegrityError:
            return jsonify(error='该账号已存在或已归档'), 409
        return None

    @app.post('/api/account/login')
    def account_login():
        if not ready:
            return jsonify(error='请先在 Docker 项目配置管理员账号和密码'), 503
        if not attempt():
            return jsonify(error='请稍后再试'), 429
        values = credentials()
        if values:
            name, entered = values
            if name == admin:
                if hmac.compare_digest(password.encode(), entered.encode()):
                    return sign_in(name, 'admin')
            else:
                with closing(library.connect()) as db:
                    row = db.execute('''SELECT password_hash, token, disabled FROM members
                                        LEFT JOIN member_access USING(username) WHERE username=?''',
                                     (name,)).fetchone()
                if row and not row['disabled'] and check_password_hash(row['password_hash'], entered):
                    return sign_in(name, 'member', row['token'])
        return jsonify(error='账号或密码错误'), 401

    @app.post('/api/account/register')
    def account_register():
        if not ready:
            return jsonify(error='管理员账号尚未配置'), 503
        if not attempt():
            return jsonify(error='请稍后再试'), 429
        values = credentials()
        problem = create_member(values)
        return problem if problem else (sign_in(values[0], 'member'), 201)

    @app.route('/api/admin/users', methods=['GET', 'POST'])
    def admin_users():
        if request.method == 'POST':
            problem = create_member(credentials())
            return problem if problem else (jsonify(ok=True), 201)
        with closing(library.connect()) as db:
            rows = db.execute('''SELECT username, COALESCE(disabled,0) AS disabled FROM members
                                 LEFT JOIN member_access USING(username) ORDER BY disabled,username''')
            return jsonify(admin=admin, items=[dict(row) for row in rows])

    @app.delete('/api/admin/users/<name>')
    def admin_user_remove(name):
        with closing(library.connect()) as db, db:
            changed = db.execute('''INSERT INTO member_access(username,token,disabled)
                                   SELECT username,?,1 FROM members WHERE username=?
                                   ON CONFLICT(username) DO UPDATE SET token=excluded.token,disabled=1''',
                                 (secrets.token_urlsafe(24), name)).rowcount
        return jsonify(ok=True) if changed else (jsonify(error='成员不存在'), 404)

    @app.post('/api/account/logout')
    def account_logout():
        session.clear()
        return jsonify(ok=True)


    @app.route('/api/ai/library', methods=['GET', 'POST', 'DELETE'])
    def ai_library():
        user = session['user']
        with closing(library.connect()) as db, db:
            if request.method == 'GET':
                rows = db.execute('''SELECT assets.id, assets.path, ai_library.added FROM ai_library
                    JOIN assets ON assets.id=ai_library.asset WHERE username=? ORDER BY added DESC, assets.path''', (user,))
                return jsonify(items=[dict(row) for row in rows])
            data = request.get_json(silent=True)
            identity = data.get('id') if isinstance(data, dict) else None
            if not isinstance(identity, str) or not re.fullmatch(r'[0-9a-f]{64}', identity):
                return jsonify(error='素材编号无效'), 400
            if request.method == 'DELETE':
                db.execute('DELETE FROM ai_library WHERE username=? AND asset=?', (user, identity))
            else:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM assets WHERE id=? AND error IS NULL', (identity,)).fetchone():
                    return jsonify(error='素材不存在'), 404
                db.execute("INSERT OR IGNORE INTO ai_library VALUES (?,?,unixepoch())", (user, identity))
        return jsonify(ok=True)
