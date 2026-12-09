from urllib.parse import urlparse
from flask import Blueprint, render_template, redirect, url_for, request, flash
from flask_login import login_user, logout_user, login_required, current_user
from app.models import Usuario

auth_bp = Blueprint('auth', __name__)


def _url_segura_local(destino):
    if not destino:
        return False
    parsed = urlparse(destino)
    return parsed.scheme == '' and parsed.netloc == '' and destino.startswith('/') and not destino.startswith('//')


@auth_bp.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('agenda.index'))
    return redirect(url_for('auth.login'))


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('agenda.index'))

    if request.method == 'POST':
        acesso_digitado = request.form.get('email', '').strip()
        senha = request.form.get('senha', '')
        lembrar = request.form.get('lembrar') == 'on'

        usuario = Usuario.query.filter(
            ((Usuario.email == acesso_digitado) | (Usuario.nome == acesso_digitado)),
            Usuario.ativo == True,
        ).first()

        if usuario and usuario.check_senha(senha):
            login_user(usuario, remember=lembrar)
            next_page = request.args.get('next')
            if _url_segura_local(next_page):
                return redirect(next_page)
            return redirect(url_for('agenda.index'))
        else:
            flash('E-mail, usuário ou senha incorretos.', 'error')

    return render_template('auth/login.html')


@auth_bp.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('auth.login'))
