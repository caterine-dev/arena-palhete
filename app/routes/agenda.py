from datetime import datetime, date, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.models import db, Reserva
from app.services.google_calendar import (
    listar_eventos_dia,
    listar_eventos_periodo,
    remover_evento_por_reserva,
    invalidar_cache_dia,
)
from app.services.google_sheets import sincronizar_reserva_avulsa
from app.services.pagamentos import extrair_pagamento_misto, aplicar_itens_pagamento
from app.services.mensalidades import (
    listar_alertas_mensalistas,
    garantir_reservas_contratos_no_periodo,
)
from app.services.disponibilidade import (
    obter_horario_funcionamento,
    verificar_conflito_horario,
    montar_agenda_dia,
)

agenda_bp = Blueprint('agenda', __name__, url_prefix='/agenda')

DIAS_SEMANA_CURTO = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom']
DIAS_SEMANA_COMPLETO = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo']


def _formatar_faixas_whatsapp(faixas_livres):
    """Formata faixas livres (>= 60 min) no formato '19:00 às 20:00 | 21:30 às 00:00'."""
    partes = []
    for f in faixas_livres:
        if f.get('duracao_min', 0) < 60:
            continue
        fim_txt = '00:00' if f['fim'] == '23:59' else f['fim']
        partes.append(f"{f['inicio']} às {fim_txt}")
    return ' | '.join(partes)


def _montar_texto_whatsapp_semana(dias_semana, inicio_semana, fim_semana, hoje):
    linhas = [
        '🏟️ *Arena Palhete — Horários Livres*',
        f'Semana de {inicio_semana.strftime("%d/%m")} a {fim_semana.strftime("%d/%m")}:',
        '',
    ]
    incluiu_algum = False
    for d in dias_semana:
        if d['data'] < hoje:
            continue
        incluiu_algum = True
        cabecalho = f"📅 *{d['dia_curto']} ({d['data'].strftime('%d/%m')}):*"
        faixas_txt = _formatar_faixas_whatsapp(d['faixas_livres'])
        if faixas_txt:
            linhas.append(f'{cabecalho} {faixas_txt}')
        else:
            linhas.append(f'{cabecalho} Lotado')

    if not incluiu_algum:
        for d in dias_semana:
            cabecalho = f"📅 *{d['dia_curto']} ({d['data'].strftime('%d/%m')}):*"
            faixas_txt = _formatar_faixas_whatsapp(d['faixas_livres'])
            if faixas_txt:
                linhas.append(f'{cabecalho} {faixas_txt}')
            else:
                linhas.append(f'{cabecalho} Lotado')

    linhas.append('')
    linhas.append('Qual horário você prefere reservar? ⚽')
    return '\n'.join(linhas)


def _montar_texto_whatsapp_dia(data_selecionada, faixas_livres):
    dia_nome = DIAS_SEMANA_COMPLETO[data_selecionada.weekday()]
    linhas = [
        '🏟️ *Arena Palhete — Horários Livres*',
        f'📅 *{dia_nome} ({data_selecionada.strftime("%d/%m/%Y")}):*',
    ]
    faixas_txt = _formatar_faixas_whatsapp(faixas_livres)
    if faixas_txt:
        linhas.append(faixas_txt)
        linhas.append('')
        linhas.append('Qual horário você prefere reservar? ⚽')
    else:
        linhas.append('Todos os horários deste dia já estão ocupados.')
    return '\n'.join(linhas)


@agenda_bp.route('/')
@login_required
def index():
    hoje = date.today()
    data_str = request.args.get('data', hoje.strftime('%Y-%m-%d'))
    visao = request.args.get('visao', 'dia').strip().lower()
    if visao not in ('dia', 'semana'):
        visao = 'dia'

    try:
        data_selecionada = datetime.strptime(data_str, '%Y-%m-%d').date()
    except ValueError:
        data_selecionada = hoje
        flash('Data inválida. Exibindo a agenda de hoje.', 'warning')

    forcar_atualizacao = request.args.get('atualizar') == '1'

    data_anterior = (data_selecionada - timedelta(days=1)).strftime('%Y-%m-%d')
    data_seguinte = (data_selecionada + timedelta(days=1)).strftime('%Y-%m-%d')

    inicio_semana = data_selecionada - timedelta(days=data_selecionada.weekday())
    fim_semana = inicio_semana + timedelta(days=6)
    semana_anterior = (inicio_semana - timedelta(days=7)).strftime('%Y-%m-%d')
    semana_seguinte = (inicio_semana + timedelta(days=7)).strftime('%Y-%m-%d')
    alertas_mensalistas = listar_alertas_mensalistas(hoje)

    if visao == 'semana':
        # Garante sob demanda que contratos contínuos (sem data fim) existam nesta semana
        garantir_reservas_contratos_no_periodo(inicio_semana, fim_semana)
        # Uma única consulta ao banco e uma única chamada ao Google Agenda para os 7 dias
        reservas_semana = (
            Reserva.query.filter(
                Reserva.data >= inicio_semana,
                Reserva.data <= fim_semana,
                Reserva.status != 'cancelada',
            )
            .order_by(Reserva.data.asc(), Reserva.hora_inicio.asc())
            .all()
        )
        reservas_por_dia = {}
        for r in reservas_semana:
            reservas_por_dia.setdefault(r.data, []).append(r)

        eventos_por_dia, google_status, google_msg = listar_eventos_periodo(
            inicio_semana, fim_semana, force_refresh=forcar_atualizacao
        )

        dias_semana = []
        total_horarios_livres_semana = 0

        for i in range(7):
            dia_atual = inicio_semana + timedelta(days=i)
            exp = obter_horario_funcionamento(dia_atual)
            res_dia = reservas_por_dia.get(dia_atual, [])
            evs_dia = eventos_por_dia.get(dia_atual, [])
            grade_dia = montar_agenda_dia(exp['abre_min'], exp['fecha_min'], res_dia, evs_dia)

            qtd_livres = len(grade_dia['horarios_disponiveis'])
            if dia_atual >= hoje:
                total_horarios_livres_semana += qtd_livres

            total_ocupados = len(res_dia) + grade_dia['total_eventos_google_externos']

            dias_semana.append({
                'data': dia_atual,
                'data_iso': dia_atual.strftime('%Y-%m-%d'),
                'dia_curto': DIAS_SEMANA_CURTO[i],
                'dia_completo': DIAS_SEMANA_COMPLETO[i],
                'eh_hoje': dia_atual == hoje,
                'eh_passado': dia_atual < hoje,
                'expediente': exp,
                'horarios_disponiveis': grade_dia['horarios_disponiveis'],
                'faixas_livres': grade_dia['faixas_livres'],
                'total_ocupados': total_ocupados,
            })

        texto_whatsapp = _montar_texto_whatsapp_semana(dias_semana, inicio_semana, fim_semana, hoje)

        return render_template(
            'agenda/index.html',
            visao='semana',
            hoje=hoje,
            data_selecionada=data_selecionada,
            data_anterior=data_anterior,
            data_seguinte=data_seguinte,
            inicio_semana=inicio_semana,
            fim_semana=fim_semana,
            semana_anterior=semana_anterior,
            semana_seguinte=semana_seguinte,
            dias_semana=dias_semana,
            total_horarios_livres_semana=total_horarios_livres_semana,
            texto_whatsapp=texto_whatsapp,
            alertas_mensalistas=alertas_mensalistas,
            google_status=google_status,
            google_msg=google_msg,
        )

    # Visão diária (detalhada)
    garantir_reservas_contratos_no_periodo(data_selecionada, data_selecionada)
    expediente = obter_horario_funcionamento(data_selecionada)

    reservas = (
        Reserva.query.filter_by(data=data_selecionada)
        .filter(Reserva.status != 'cancelada')
        .order_by(Reserva.hora_inicio.asc())
        .all()
    )

    eventos_google, google_status, google_msg = listar_eventos_dia(
        data_selecionada, force_refresh=forcar_atualizacao
    )

    grade = montar_agenda_dia(
        expediente['abre_min'],
        expediente['fecha_min'],
        reservas,
        eventos_google,
    )

    texto_whatsapp = _montar_texto_whatsapp_dia(data_selecionada, grade['faixas_livres'])

    return render_template(
        'agenda/index.html',
        visao='dia',
        hoje=hoje,
        reservas=reservas,
        data_selecionada=data_selecionada,
        data_anterior=data_anterior,
        data_seguinte=data_seguinte,
        inicio_semana=inicio_semana,
        fim_semana=fim_semana,
        semana_anterior=semana_anterior,
        semana_seguinte=semana_seguinte,
        expediente=expediente,
        slots=grade['slots'],
        horarios_disponiveis=grade['horarios_disponiveis'],
        faixas_livres=grade['faixas_livres'],
        reservas_sincronizadas=grade['reservas_sincronizadas'],
        total_eventos_google_externos=grade['total_eventos_google_externos'],
        texto_whatsapp=texto_whatsapp,
        alertas_mensalistas=alertas_mensalistas,
        google_status=google_status,
        google_msg=google_msg,
    )


@agenda_bp.route('/verificar-disponibilidade')
@login_required
def verificar_disponibilidade():
    data_str = request.args.get('data')
    inicio_str = request.args.get('inicio')
    fim_str = request.args.get('fim')
    if not all([data_str, inicio_str, fim_str]):
        return jsonify({'disponivel': False, 'motivo': 'Informe data, início e fim.'})

    try:
        data_alvo = datetime.strptime(data_str, '%Y-%m-%d').date()
        h_ini = datetime.strptime(inicio_str, '%H:%M').time()
        h_fim = datetime.strptime(fim_str, '%H:%M').time()
    except ValueError:
        return jsonify({'disponivel': False, 'motivo': 'Formato de data ou hora inválido.'})

    resultado = verificar_conflito_horario(data_alvo, h_ini, h_fim, consultar_google=True)
    if resultado['conflito']:
        origem_txt = 'Google Agenda' if resultado['origem'] == 'google_calendar' else 'Sistema'
        return jsonify({
            'disponivel': False,
            'origem': resultado['origem'],
            'motivo': f"Horário ocupado ({origem_txt}): {resultado['descricao']}",
        })
    return jsonify({'disponivel': True, 'origem': None, 'motivo': None})


@agenda_bp.route('/<int:reserva_id>/iniciar', methods=['POST'])
@login_required
def iniciar(reserva_id):
    reserva = db.get_or_404(Reserva, reserva_id)
    reserva.status = 'em andamento'
    db.session.commit()
    sincronizar_reserva_avulsa(reserva, usuario_nome=current_user.nome)
    flash('Partida iniciada!', 'success')
    return redirect(url_for('agenda.index', data=reserva.data.strftime('%Y-%m-%d')))


@agenda_bp.route('/<int:reserva_id>/finalizar', methods=['POST'])
@login_required
def finalizar(reserva_id):
    reserva = db.get_or_404(Reserva, reserva_id)
    reserva.status = 'finalizada'
    db.session.commit()
    sincronizar_reserva_avulsa(reserva, usuario_nome=current_user.nome)
    flash('Partida finalizada!', 'success')
    return redirect(url_for('agenda.index', data=reserva.data.strftime('%Y-%m-%d')))


@agenda_bp.route('/<int:reserva_id>/cancelar', methods=['POST'])
@login_required
def cancelar(reserva_id):
    reserva = db.get_or_404(Reserva, reserva_id)
    reserva.status = 'cancelada'
    db.session.commit()

    cliente_nome = reserva.cliente.nome if reserva.cliente else ''
    removido_google = remover_evento_por_reserva(reserva, cliente_nome)
    invalidar_cache_dia(reserva.data)
    sincronizar_reserva_avulsa(reserva, usuario_nome=current_user.nome)

    if removido_google:
        flash('Reserva cancelada no sistema e removida do Google Agenda.', 'success')
    else:
        flash('Reserva cancelada.', 'success')
    return redirect(url_for('agenda.index', data=reserva.data.strftime('%Y-%m-%d')))


@agenda_bp.route('/<int:reserva_id>/cobrar', methods=['POST'])
@login_required
def cobrar(reserva_id):
    reserva = db.get_or_404(Reserva, reserva_id)
    if reserva.pagamento:
        forma_sel = request.form.get('forma', reserva.pagamento.forma or 'pix').strip()
        forma_final, itens_pgto, erro_pgto = extrair_pagamento_misto(
            request.form, forma_sel, reserva.pagamento.valor, exigir_soma_exata=True
        )
        if erro_pgto:
            flash(erro_pgto, 'error')
            return redirect(url_for('agenda.index', data=reserva.data.strftime('%Y-%m-%d')))

        aplicar_itens_pagamento(reserva.pagamento, forma_final, itens_pgto)
        reserva.pagamento.status = 'pago'
        reserva.pagamento.criado_em = datetime.utcnow()
        db.session.commit()
        sincronizar_reserva_avulsa(reserva, usuario_nome=current_user.nome)
        flash('Pagamento recebido e registrado no Financeiro e na Planilha!', 'success')
    return redirect(url_for('agenda.index', data=reserva.data.strftime('%Y-%m-%d')))
