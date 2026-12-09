from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from app.models import db, Usuario

usuarios_bp = Blueprint('usuarios', __name__, url_prefix='/usuarios')


@usuarios_bp.route('/')
@login_required
def index():
    if not current_user.is_gerente():
        flash('Acesso restrito para Gerentes.', 'error')
        return redirect(url_for('agenda.index'))

    usuarios = Usuario.query.order_by(Usuario.nome.asc()).all()
    return render_template('usuarios/index.html', usuarios=usuarios)


@usuarios_bp.route('/novo', methods=['GET', 'POST'])
@login_required
def novo():
    if not current_user.is_gerente():
        flash('Acesso restrito para Gerentes.', 'error')
        return redirect(url_for('agenda.index'))

    if request.method == 'POST':
        nome = request.form.get('nome', '').strip()
        email = request.form.get('email', '').strip().lower()
        senha = request.form.get('senha', '')
        perfil = request.form.get('perfil', 'funcionario').strip()

        if not nome or not email or not senha:
            flash('Preencha nome, e-mail e senha.', 'error')
            return redirect(url_for('usuarios.novo'))

        if len(senha) < 4:
            flash('A senha deve ter pelo menos 4 caracteres.', 'error')
            return redirect(url_for('usuarios.novo'))

        if perfil not in ('funcionario', 'gerente'):
            perfil = 'funcionario'

        if Usuario.query.filter_by(email=email).first():
            flash('Este email (login) já está em uso por outro funcionário.', 'error')
            return redirect(url_for('usuarios.novo'))

        novo_usuario = Usuario(nome=nome, email=email, perfil=perfil)
        novo_usuario.set_senha(senha)
        db.session.add(novo_usuario)
        db.session.commit()

        flash('Funcionário cadastrado com sucesso!', 'success')
        return redirect(url_for('usuarios.index'))

    return render_template('usuarios/novo.html')


@usuarios_bp.route('/<int:usuario_id>/status', methods=['POST'])
@login_required
def toggle_status(usuario_id):
    if not current_user.is_gerente():
        flash('Acesso restrito para Gerentes.', 'error')
        return redirect(url_for('agenda.index'))

    usuario = db.get_or_404(Usuario, usuario_id)

    if usuario.id == current_user.id:
        flash('Você não pode desativar o seu próprio usuário logado.', 'error')
    else:
        usuario.ativo = not usuario.ativo
        db.session.commit()
        status_msg = 'ativado' if usuario.ativo else 'desativado (sem acesso)'
        flash(f'Acesso do funcionário {status_msg}.', 'success')

    return redirect(url_for('usuarios.index'))
