import re
import secrets
from datetime import date
from urllib.parse import quote
from flask import Flask, request, session, flash, redirect, url_for
from flask_login import LoginManager
from flask_migrate import Migrate
from config import config
from app.models import db, Usuario

login_manager = LoginManager()
migrate = Migrate()


def _gerar_csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_hex(32)
        session['_csrf_token'] = token
    return token


def _whatsapp_link(telefone, mensagem=''):
    digitos = re.sub(r'\D', '', str(telefone or ''))
    if not digitos:
        return ''
    if not digitos.startswith('55') and len(digitos) in (10, 11):
        digitos = '55' + digitos
    base = f'https://wa.me/{digitos}'
    if mensagem:
        return f'{base}?text={quote(mensagem)}'
    return base


def create_app(config_name='default'):
    app = Flask(__name__)
    app.config.from_object(config[config_name])

    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)

    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Faça login para acessar esta página.'
    login_manager.login_message_category = 'warning'

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return db.session.get(Usuario, int(user_id))
        except (TypeError, ValueError):
            return None

    @app.before_request
    def validar_csrf():
        if app.config.get('WTF_CSRF_ENABLED', True) is False:
            return
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            token_sessao = session.get('_csrf_token')
            token_req = request.form.get('csrf_token') or request.headers.get('X-CSRFToken')
            if not token_sessao or not token_req or not secrets.compare_digest(token_sessao, token_req):
                flash('Sessão expirada ou requisição inválida. Tente novamente.', 'error')
                return redirect(request.referrer or url_for('auth.login'))

    @app.errorhandler(413)
    def arquivo_muito_grande(_err):
        flash('Arquivo muito grande! O tamanho máximo permitido é 16 MB.', 'error')
        return redirect(request.referrer or url_for('contratos.index'))

    @app.context_processor
    def utility_processor():
        from flask_login import current_user
        qtd_atrasados = 0
        if current_user.is_authenticated:
            try:
                from app.services.mensalidades import listar_alertas_mensalistas
                qtd_atrasados = len(listar_alertas_mensalistas()['atrasados'])
            except Exception:
                qtd_atrasados = 0
        return dict(
            enumerate=enumerate,
            hoje_iso=date.today().isoformat(),
            csrf_token=_gerar_csrf_token,
            whatsapp_link=_whatsapp_link,
            qtd_mensalistas_atrasados=qtd_atrasados,
        )

    @app.route('/favicon.ico')
    def favicon():
        import os
        from flask import send_from_directory
        return send_from_directory(
            os.path.join(app.root_path, 'static', 'img'),
            'favicon.ico',
            mimetype='image/vnd.microsoft.icon',
        )

    # Blueprints Consolidados
    from app.routes.auth import auth_bp
    from app.routes.agenda import agenda_bp
    from app.routes.clientes import clientes_bp
    from app.routes.mensalistas import mensalistas_bp
    from app.routes.contratos import contratos_bp
    from app.routes.financeiro import financeiro_bp
    from app.routes.ajustes import ajustes_bp
    from app.routes.usuarios import usuarios_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(agenda_bp)
    app.register_blueprint(clientes_bp)
    app.register_blueprint(mensalistas_bp)
    app.register_blueprint(contratos_bp)
    app.register_blueprint(financeiro_bp)
    app.register_blueprint(ajustes_bp)
    app.register_blueprint(usuarios_bp)

    # Garante criação segura de novas tabelas (ex: contratos_documentos) sem alterar tabelas existentes
    with app.app_context():
        try:
            db.create_all()
        except Exception as e:
            print(f"Aviso ao garantir tabelas no banco: {e}")

    return app
