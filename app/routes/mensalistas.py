from datetime import date, datetime, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from app.models import db, ContratoMensalista, Cliente, Pagamento, PlanoMensalista, Reserva
from app.services.disponibilidade import verificar_conflito_horario
from app.services.google_calendar import (
    criar_evento_recorrente,
    encerrar_evento_recorrente,
    invalidar_cache_dia,
)
from app.services.google_sheets import sincronizar_mensalista_mes
from app.services.pagamentos import extrair_pagamento_misto, aplicar_itens_pagamento
from app.services.mensalidades import (
    avaliar_status_mensalidade,
    obter_dia_vencimento,
    gerar_reservas_contrato,
    proxima_data_dia_semana,
)

mensalistas_bp = Blueprint('mensalistas', __name__, url_prefix='/mensalistas')


DIAS_SEMANA_NOMES = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo']


@mensalistas_bp.route('/')
@login_required
def index():
    filtro = request.args.get('filtro', 'todos')
    busca = request.args.get('q', '').strip()
    hoje = date.today()
    mes, ano = hoje.month, hoje.year
    dia_vencimento = obter_dia_vencimento()

    contratos = ContratoMensalista.query.filter(
        ContratoMensalista.cliente_id.isnot(None),
        ContratoMensalista.status == 'ativo',
    ).all()

    qtd_atrasados = 0
    qtd_pendentes = 0
    qtd_pagos = 0
    total_valor_atrasado = 0.0
    resultado = []

    ordem_status = {'atrasado': 0, 'vence_hoje': 1, 'pendente': 2, 'pago': 3}

    for c in contratos:
        info = avaliar_status_mensalidade(
            c, mes=mes, ano=ano, hoje=hoje, dia_vencimento=dia_vencimento
        )
        status_detalhado = info['status']  # pago | atrasado | vence_hoje | pendente
        status_pgto = 'pago' if info['pago'] else 'pendente'

        if info['pago']:
            qtd_pagos += 1
        else:
            qtd_pendentes += 1
            if info['atrasado']:
                qtd_atrasados += 1
                total_valor_atrasado += float(c.plano.valor_mensal) if c.plano else 0.0

        if filtro == 'ativos' and not info['pago']:
            continue
        if filtro == 'pendentes' and info['pago']:
            continue
        if filtro == 'atrasados' and not info['atrasado']:
            continue

        if busca:
            nome_cli = (c.cliente.nome if c.cliente else '').lower()
            tel_cli = (c.cliente.telefone if c.cliente else '').lower()
            if busca.lower() not in nome_cli and busca.lower() not in tel_cli:
                continue

        dia_nome = DIAS_SEMANA_NOMES[c.dia_semana] if 0 <= c.dia_semana <= 6 else ''
        resultado.append({
            'contrato': c,
            'status_pgto': status_pgto,
            'status_detalhado': status_detalhado,
            'atrasado': info['atrasado'],
            'vence_hoje': info['vence_hoje'],
            'dias_atraso': info['dias_atraso'],
            'dias_restantes': info['dias_restantes'],
            'dia_nome': dia_nome,
            'doc_contrato': c.documentos[0] if c.documentos else None,
        })

    # Ordena colocando atrasados primeiro no topo
    resultado.sort(key=lambda item: (
        ordem_status.get(item['status_detalhado'], 9),
        -item['dias_atraso'],
        (item['contrato'].cliente.nome if item['contrato'].cliente else '').lower(),
    ))

    return render_template(
        'mensalistas/index.html',
        resultado=resultado,
        filtro=filtro,
        busca=busca,
        mes=mes,
        ano=ano,
        dia_vencimento=dia_vencimento,
        qtd_atrasados=qtd_atrasados,
        qtd_pendentes=qtd_pendentes,
        qtd_pagos=qtd_pagos,
        total_valor_atrasado=total_valor_atrasado,
    )


@mensalistas_bp.route('/novo', methods=['GET', 'POST'])
@login_required
def novo():
    if request.method == 'POST':
        cliente_id_str = request.form.get('cliente_id', '').strip()
        plano_id_str = request.form.get('plano_id', '').strip()
        frequencia = request.form.get('frequencia', 'mensalista').strip()
        dia_semana_str = request.form.get('dia_semana', '').strip()
        hora_inicio_str = request.form.get('hora_inicio', '').strip()
        data_inicio_str = request.form.get('data_inicio', '').strip()
        data_fim_str = request.form.get('data_fim', '').strip()
        ja_no_google = request.form.get('ja_no_google') == 'on'

        if frequencia not in ('mensalista', 'quinzenalista'):
            frequencia = 'mensalista'

        try:
            cliente_id = int(cliente_id_str)
            plano_id = int(plano_id_str)
            dia_semana_escolhido = int(dia_semana_str)
            h, m = map(int, hora_inicio_str.split(':'))
            data_inicio = datetime.strptime(data_inicio_str, '%Y-%m-%d').date() if data_inicio_str else date.today()
            data_final = datetime.strptime(data_fim_str, '%Y-%m-%d').date() if data_fim_str else None
        except (ValueError, TypeError):
            flash('Preencha todos os campos corretamente.', 'error')
            return redirect(url_for('mensalistas.novo'))

        if data_final and data_final < data_inicio:
            flash('A data final deve ser igual ou posterior à data inicial.', 'error')
            return redirect(url_for('mensalistas.novo'))

        cliente = db.session.get(Cliente, cliente_id)
        plano = db.session.get(PlanoMensalista, plano_id)
        if not cliente or not plano:
            flash('Cliente ou plano não encontrado.', 'error')
            return redirect(url_for('mensalistas.novo'))

        inicio_dt = datetime.combine(date.today(), datetime.min.time()).replace(hour=h, minute=m)
        fim_dt = inicio_dt + timedelta(minutes=plano.duracao_minutos)
        hora_inicio_time = inicio_dt.time()
        hora_fim_time = fim_dt.time()

        novo_contrato = ContratoMensalista(
            cliente_id=cliente.id,
            plano_id=plano.id,
            frequencia=frequencia,
            dia_semana=dia_semana_escolhido,
            hora_inicio=hora_inicio_time,
            hora_fim=hora_fim_time,
            data_inicio=data_inicio,
            data_fim=data_final,
            status='ativo',
        )
        cliente.tipo = frequencia
        db.session.add(novo_contrato)
        db.session.flush()

        primeira_data, reservas_criadas, datas_conflito = gerar_reservas_contrato(
            novo_contrato,
            horizonte_dias=90,
            consultar_google=(not ja_no_google),
            ja_no_google=ja_no_google,
        )

        db.session.commit()

        if not ja_no_google:
            try:
                criar_evento_recorrente(novo_contrato, cliente.nome, primeira_data)
            except Exception as e:
                print(f"Erro ao sincronizar contrato recorrente com Google Agenda: {e}")

        try:
            sincronizar_mensalista_mes(novo_contrato, usuario_nome=current_user.nome)
        except Exception as e:
            print(f"Erro ao sincronizar mensalista no Google Sheets: {e}")

        if datas_conflito:
            resumo = ', '.join(datas_conflito[:5])
            flash(
                f'Contrato contínuo gerado com {len(reservas_criadas)} reserva(s) inicial(is). Datas ocupadas ignoradas: {resumo}.',
                'info',
            )
        else:
            flash('Contrato contínuo gerado e sincronizado com a agenda!', 'success')
        return redirect(url_for('mensalistas.index'))

    clientes = Cliente.query.order_by(Cliente.nome.asc()).all()
    planos = PlanoMensalista.query.all()
    return render_template('mensalistas/novo.html', clientes=clientes, planos=planos)


@mensalistas_bp.route('/cobrar/<int:contrato_id>', methods=['POST'])
@login_required
def cobrar(contrato_id):
    contrato = db.get_or_404(ContratoMensalista, contrato_id)
    hoje = datetime.now()
    mes_ref = f"{hoje.year}-{hoje.month:02d}"

    ja_pago = Pagamento.query.filter_by(
        contrato_id=contrato.id,
        tipo='mensalidade',
        mes_referencia=mes_ref,
        status='pago',
    ).first()

    if ja_pago:
        flash(f'A mensalidade de {contrato.cliente.nome} ({mes_ref}) já está paga.', 'info')
    else:
        forma_sel = request.form.get('forma', 'pix').strip()
        forma_final, itens_pgto, erro_pgto = extrair_pagamento_misto(
            request.form, forma_sel, contrato.plano.valor_mensal, exigir_soma_exata=True
        )
        if erro_pgto:
            flash(erro_pgto, 'error')
            next_url = request.form.get('next', '').strip()
            if next_url.startswith('/') and not next_url.startswith('//'):
                return redirect(next_url)
            return redirect(url_for('mensalistas.index'))

        pagamento = Pagamento(
            cliente_id=contrato.cliente_id,
            contrato_id=contrato.id,
            tipo='mensalidade',
            valor=contrato.plano.valor_mensal,
            forma=forma_final,
            status='pago',
            mes_referencia=mes_ref,
        )
        db.session.add(pagamento)
        db.session.flush()
        aplicar_itens_pagamento(pagamento, forma_final, itens_pgto)
        db.session.commit()
        sincronizar_mensalista_mes(
            contrato, hoje.month, hoje.year, pagamento=pagamento, usuario_nome=current_user.nome
        )
        flash(f'Pagamento de {contrato.cliente.nome} registrado!', 'success')

    next_url = request.form.get('next', '').strip()
    if next_url.startswith('/') and not next_url.startswith('//'):
        return redirect(next_url)
    return redirect(url_for('mensalistas.index'))


@mensalistas_bp.route('/<int:contrato_id>/editar', methods=['GET', 'POST'])
@login_required
def editar(contrato_id):
    contrato = db.get_or_404(ContratoMensalista, contrato_id)
    planos = PlanoMensalista.query.all()

    if request.method == 'POST':
        try:
            novo_plano_id = int(request.form.get('plano_id'))
            nova_frequencia = request.form.get('frequencia', contrato.frequencia).strip()
            novo_dia_semana = int(request.form.get('dia_semana'))
            hora_inicio_str = request.form.get('hora_inicio', '').strip()
            hora_fim_str = request.form.get('hora_fim', '').strip()
            nova_hora_inicio = datetime.strptime(hora_inicio_str, '%H:%M').time()
            nova_hora_fim = datetime.strptime(hora_fim_str, '%H:%M').time()
        except (ValueError, TypeError):
            flash('Dados inválidos ao atualizar contrato.', 'error')
            return redirect(url_for('mensalistas.editar', contrato_id=contrato_id))

        if nova_frequencia not in ('mensalista', 'quinzenalista'):
            nova_frequencia = 'mensalista'

        dia_antigo = contrato.dia_semana
        ini_antigo = contrato.hora_inicio
        fim_antigo = contrato.hora_fim
        freq_antiga = contrato.frequencia

        contrato.plano_id = novo_plano_id
        contrato.frequencia = nova_frequencia
        contrato.dia_semana = novo_dia_semana
        contrato.hora_inicio = nova_hora_inicio
        contrato.hora_fim = nova_hora_fim
        if contrato.cliente:
            contrato.cliente.tipo = nova_frequencia

        # Atualiza reservas futuras ainda confirmadas que pertenciam ao padrão anterior
        hoje = date.today()
        reservas_futuras = Reserva.query.filter(
            Reserva.cliente_id == contrato.cliente_id,
            Reserva.data >= hoje,
            Reserva.status == 'confirmada',
            Reserva.tipo.in_(['mensalista', 'quinzenalista']),
            Reserva.hora_inicio == ini_antigo,
            Reserva.hora_fim == fim_antigo,
        ).all()

        mudou_horario = (
            dia_antigo != novo_dia_semana
            or ini_antigo != nova_hora_inicio
            or fim_antigo != nova_hora_fim
            or freq_antiga != nova_frequencia
        )

        nome_cli = contrato.cliente.nome if contrato.cliente else ''
        conflitos_atualizacao = 0

        if mudou_horario and reservas_futuras:
            delta_dias = novo_dia_semana - dia_antigo
            for r in reservas_futuras:
                nova_data = r.data + timedelta(days=delta_dias)
                if nova_data < hoje:
                    nova_data += timedelta(days=7)

                conflito = verificar_conflito_horario(
                    nova_data,
                    nova_hora_inicio,
                    nova_hora_fim,
                    ignorar_reserva_id=r.id,
                    consultar_google=False,
                )
                if conflito['conflito']:
                    conflitos_atualizacao += 1
                    continue

                r.data = nova_data
                r.hora_inicio = nova_hora_inicio
                r.hora_fim = nova_hora_fim
                r.tipo = nova_frequencia

        db.session.commit()

        if mudou_horario:
            try:
                encerrar_evento_recorrente(contrato, nome_cli, a_partir_de=hoje)
                primeira_nova = proxima_data_dia_semana(hoje, novo_dia_semana)
                criar_evento_recorrente(contrato, nome_cli, primeira_nova)
                invalidar_cache_dia(None)
            except Exception as e:
                print(f"Erro ao atualizar série recorrente no Google Agenda: {e}")

        try:
            sincronizar_mensalista_mes(contrato, usuario_nome=current_user.nome)
        except Exception as e:
            print(f"Erro ao sincronizar edição de mensalista no Google Sheets: {e}")
        if conflitos_atualizacao:
            flash(
                f'Contrato atualizado! {conflitos_atualizacao} reserva(s) futura(s) mantiveram o horário antigo por conflito.',
                'info',
            )
        else:
            flash('Contrato e reservas futuras atualizados com sucesso!', 'success')
        return redirect(url_for('clientes.ficha', cliente_id=contrato.cliente_id))

    return render_template('mensalistas/editar.html', contrato=contrato, planos=planos)


@mensalistas_bp.route('/<int:contrato_id>/cancelar', methods=['POST'])
@login_required
def cancelar(contrato_id):
    contrato = db.get_or_404(ContratoMensalista, contrato_id)
    contrato.status = 'cancelado'

    # Cancela reservas futuras ainda confirmadas deste contrato para liberar a agenda
    hoje = date.today()
    reservas_futuras = Reserva.query.filter(
        Reserva.cliente_id == contrato.cliente_id,
        Reserva.data >= hoje,
        Reserva.status == 'confirmada',
        Reserva.tipo.in_(['mensalista', 'quinzenalista']),
        Reserva.hora_inicio == contrato.hora_inicio,
        Reserva.hora_fim == contrato.hora_fim,
    ).all()

    nome_cli = contrato.cliente.nome if contrato.cliente else ''
    for r in reservas_futuras:
        r.status = 'cancelada'

    db.session.commit()

    try:
        encerrar_evento_recorrente(contrato, nome_cli, a_partir_de=hoje)
        invalidar_cache_dia(None)
    except Exception as e:
        print(f"Erro ao encerrar série recorrente no Google Agenda: {e}")

    try:
        sincronizar_mensalista_mes(contrato, usuario_nome=current_user.nome)
    except Exception as e:
        print(f"Erro ao sincronizar cancelamento no Google Sheets: {e}")
    flash(
        f'Plano cancelado e {len(reservas_futuras)} reserva(s) futura(s) liberada(s) na agenda.',
        'success',
    )
    return redirect(url_for('clientes.ficha', cliente_id=contrato.cliente_id))
