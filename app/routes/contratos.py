import os
import uuid
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, send_from_directory, abort
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from app.models import db, ContratoMensalista, DocumentoContrato
from app.services.google_sheets import sincronizar_mensalista_mes

contratos_bp = Blueprint('contratos', __name__, url_prefix='/contratos')

EXTENSOES_PERMITIDAS = {'pdf', 'jpg', 'jpeg', 'png', 'webp'}
DIAS_SEMANA_NOMES = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo']


def _pasta_contratos():
    pasta = os.path.join(current_app.instance_path, 'contratos')
    os.makedirs(pasta, exist_ok=True)
    return pasta


def _extensao_valida(filename):
    if not filename or '.' not in filename:
        return None
    ext = filename.rsplit('.', 1)[1].lower()
    return ext if ext in EXTENSOES_PERMITIDAS else None


@contratos_bp.route('/')
@login_required
def index():
    filtro = request.args.get('filtro', 'todos').strip().lower()
    busca = request.args.get('q', '').strip()

    contratos = (
        ContratoMensalista.query.filter(
            ContratoMensalista.cliente_id.isnot(None),
            ContratoMensalista.status == 'ativo',
        )
        .order_by(ContratoMensalista.id.desc())
        .all()
    )

    total_enviados = 0
    total_pendentes = 0
    itens = []

    for c in contratos:
        doc_atual = c.documentos[0] if c.documentos else None
        tem_doc = doc_atual is not None
        if tem_doc:
            total_enviados += 1
        else:
            total_pendentes += 1

        if filtro == 'enviados' and not tem_doc:
            continue
        if filtro == 'pendentes' and tem_doc:
            continue

        if busca:
            nome_cli = (c.cliente.nome if c.cliente else '').lower()
            tel_cli = (c.cliente.telefone if c.cliente else '').lower()
            if busca.lower() not in nome_cli and busca.lower() not in tel_cli:
                continue

        dia_nome = DIAS_SEMANA_NOMES[c.dia_semana] if 0 <= c.dia_semana <= 6 else ''
        itens.append({
            'contrato': c,
            'documento': doc_atual,
            'todos_docs': c.documentos,
            'dia_nome': dia_nome,
        })

    return render_template(
        'contratos/index.html',
        itens=itens,
        filtro=filtro,
        busca=busca,
        total_ativos=len(contratos),
        total_enviados=total_enviados,
        total_pendentes=total_pendentes,
    )


@contratos_bp.route('/<int:contrato_id>/upload', methods=['POST'])
@login_required
def upload(contrato_id):
    contrato = db.get_or_404(ContratoMensalista, contrato_id)
    arquivo = request.files.get('arquivo')
    observacoes = request.form.get('observacoes', '').strip() or None
    next_url = request.form.get('next', '').strip()

    def _voltar():
        if next_url.startswith('/') and not next_url.startswith('//'):
            return redirect(next_url)
        return redirect(url_for('contratos.index'))

    if not arquivo or not arquivo.filename:
        flash('Selecione um arquivo (PDF ou foto do contrato assinado).', 'error')
        return _voltar()

    ext = _extensao_valida(arquivo.filename)
    if not ext:
        flash('Formato não permitido. Envie PDF, JPG, PNG ou WEBP.', 'error')
        return _voltar()

    nome_original = secure_filename(arquivo.filename) or f'contrato.{ext}'
    nome_unico = f"contrato_{contrato.id}_{uuid.uuid4().hex[:12]}.{ext}"
    pasta = _pasta_contratos()
    caminho_completo = os.path.join(pasta, nome_unico)

    arquivo.save(caminho_completo)
    tamanho = os.path.getsize(caminho_completo)

    doc = DocumentoContrato(
        contrato_id=contrato.id,
        cliente_id=contrato.cliente_id,
        nome_original=nome_original,
        nome_arquivo=nome_unico,
        content_type=arquivo.mimetype,
        tamanho_bytes=tamanho,
        observacoes=observacoes,
        enviado_por=current_user.nome,
    )
    db.session.add(doc)
    db.session.commit()
    sincronizar_mensalista_mes(contrato, usuario_nome=current_user.nome)

    nome_cli = contrato.cliente.nome if contrato.cliente else 'mensalista'
    flash(f'Contrato assinado de {nome_cli} salvo com sucesso!', 'success')
    return _voltar()


@contratos_bp.route('/arquivo/<int:doc_id>')
@login_required
def ver_arquivo(doc_id):
    doc = db.get_or_404(DocumentoContrato, doc_id)
    pasta = _pasta_contratos()
    caminho = os.path.join(pasta, doc.nome_arquivo)
    if not os.path.isfile(caminho):
        abort(404)

    baixar = request.args.get('download') == '1'
    return send_from_directory(
        pasta,
        doc.nome_arquivo,
        as_attachment=baixar,
        download_name=doc.nome_original,
        mimetype=doc.content_type or None,
    )


@contratos_bp.route('/arquivo/<int:doc_id>/excluir', methods=['POST'])
@login_required
def excluir_arquivo(doc_id):
    doc = db.get_or_404(DocumentoContrato, doc_id)
    next_url = request.form.get('next', '').strip()

    caminho = os.path.join(_pasta_contratos(), doc.nome_arquivo)
    if os.path.isfile(caminho):
        try:
            os.remove(caminho)
        except OSError as e:
            print(f"Aviso ao remover arquivo físico do contrato: {e}")

    contrato_ref = doc.contrato
    db.session.delete(doc)
    db.session.commit()
    if contrato_ref:
        sincronizar_mensalista_mes(contrato_ref, usuario_nome=current_user.nome)
    flash('Arquivo de contrato removido.', 'success')

    if next_url.startswith('/') and not next_url.startswith('//'):
        return redirect(next_url)
    return redirect(url_for('contratos.index'))
