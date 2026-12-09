import csv
import io
from datetime import datetime, timedelta, date
from flask import Blueprint, render_template, request, redirect, url_for, flash, Response
from flask_login import login_required, current_user
from app.models import Reserva, Pagamento, ContratoMensalista
from app.services.disponibilidade import obter_horario_funcionamento
from app.services.mensalidades import avaliar_status_mensalidade, obter_dia_vencimento

financeiro_bp = Blueprint('financeiro', __name__, url_prefix='/financeiro')


def _intervalo_periodo(periodo):
    hoje = date.today()
    if periodo == 'mes':
        data_inicio = hoje.replace(day=1)
        prox_mes = data_inicio.replace(day=28) + timedelta(days=4)
        data_fim = prox_mes - timedelta(days=prox_mes.day)
    else:
        data_inicio = hoje - timedelta(days=hoje.weekday())
        data_fim = data_inicio + timedelta(days=6)
    return hoje, data_inicio, data_fim


def _data_pagamento(p, fallback):
    if p.reserva:
        return p.reserva.data
    if p.criado_em:
        return p.criado_em.date() if isinstance(p.criado_em, datetime) else p.criado_em
    return fallback


@financeiro_bp.route('/')
@login_required
def index():
    if not current_user.is_gerente():
        flash('Acesso ao Financeiro restrito para Gerentes.', 'error')
        return redirect(url_for('agenda.index'))

    periodo = request.args.get('periodo', 'semana')
    if periodo not in ('semana', 'mes'):
        periodo = 'semana'

    hoje, data_inicio, data_fim = _intervalo_periodo(periodo)

    # 1. Faturamento total e por dia da semana
    pagamentos = Pagamento.query.filter_by(status='pago').all()

    faturamento_total = 0.0
    total_mensalidades = 0.0
    total_avulsos = 0.0
    faturamento_dias = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    for p in pagamentos:
        data_pgto = _data_pagamento(p, hoje)
        if data_inicio <= data_pgto <= data_fim:
            faturamento_total += float(p.valor)
            if p.tipo == 'mensalidade':
                total_mensalidades += float(p.valor)
            else:
                total_avulsos += float(p.valor)
            faturamento_dias[data_pgto.weekday()] += float(p.valor)

    # 2. Total de reservas e taxa de ocupação
    reservas = Reserva.query.filter(Reserva.data >= data_inicio, Reserva.data <= data_fim).all()
    reservas_validas = [r for r in reservas if r.status in ('confirmada', 'em andamento', 'finalizada')]
    total_reservas = len(reservas_validas)
    minutos_ocupados = sum(r.duracao_minutos() for r in reservas_validas)

    minutos_totais = 0
    dia_cursor = data_inicio
    while dia_cursor <= data_fim:
        exp = obter_horario_funcionamento(dia_cursor)
        minutos_totais += max(0, exp['fecha_min'] - exp['abre_min'])
        dia_cursor += timedelta(days=1)

    taxa_ocupacao = 0.0
    if minutos_totais > 0:
        taxa_ocupacao = max(0.0, min(100.0, (minutos_ocupados / minutos_totais) * 100))

    # 3. Pendências e atrasos de mensalistas do mês atual (vencimento dia 15)
    dia_vencimento = obter_dia_vencimento()
    contratos_ativos = ContratoMensalista.query.filter_by(status='ativo').all()
    pendentes = []
    qtd_atrasados = 0
    for c in contratos_ativos:
        info = avaliar_status_mensalidade(
            c, mes=hoje.month, ano=hoje.year, hoje=hoje, dia_vencimento=dia_vencimento
        )
        if not info['pago']:
            if info['atrasado']:
                qtd_atrasados += 1
            pendentes.append({
                'contrato': c,
                'atrasado': info['atrasado'],
                'vence_hoje': info['vence_hoje'],
                'dias_atraso': info['dias_atraso'],
            })

    pendentes.sort(key=lambda item: (0 if item['atrasado'] else 1, -item['dias_atraso']))

    return render_template(
        'financeiro/index.html',
        faturamento_total=faturamento_total,
        total_mensalidades=total_mensalidades,
        total_avulsos=total_avulsos,
        faturamento_dias=faturamento_dias,
        total_reservas=total_reservas,
        taxa_ocupacao=round(taxa_ocupacao, 1),
        pendentes=pendentes,
        qtd_atrasados=qtd_atrasados,
        dia_vencimento=dia_vencimento,
        periodo=periodo,
    )


@financeiro_bp.route('/exportar')
@login_required
def exportar():
    if not current_user.is_gerente():
        flash('Acesso ao Financeiro restrito para Gerentes.', 'error')
        return redirect(url_for('agenda.index'))

    periodo = request.args.get('periodo', 'semana')
    if periodo not in ('semana', 'mes'):
        periodo = 'semana'

    hoje, data_inicio, data_fim = _intervalo_periodo(periodo)
    pagamentos = Pagamento.query.filter_by(status='pago').order_by(Pagamento.criado_em.desc()).all()

    output = io.StringIO()
    # BOM UTF-8 para compatibilidade direta com Excel em português
    output.write('\ufeff')
    writer = csv.writer(output, delimiter=';')
    writer.writerow(['Data', 'Cliente', 'Tipo', 'Forma de Pagamento', 'Valor (R$)', 'Status', 'Mês Referência'])

    for p in pagamentos:
        data_pgto = _data_pagamento(p, hoje)
        if data_inicio <= data_pgto <= data_fim:
            writer.writerow([
                data_pgto.strftime('%d/%m/%Y'),
                p.cliente.nome if p.cliente else 'N/A',
                p.tipo,
                p.resumo_formas(),
                f"{p.valor:.2f}".replace('.', ','),
                p.status,
                p.mes_referencia or '-',
            ])

    nome_arquivo = f"financeiro_arena_palhete_{periodo}_{hoje.strftime('%Y%m%d')}.csv"
    return Response(
        output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename={nome_arquivo}'},
    )
