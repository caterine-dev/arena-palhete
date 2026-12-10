from datetime import date, timedelta
from app.models import db, Configuracao, ContratoMensalista, Reserva
from app.services.disponibilidade import para_minutos, intervalos_sobrepoem
from app.services.google_calendar import listar_eventos_periodo, _nomes_compativeis

DEFAULT_DIA_VENCIMENTO = 15
DIAS_SEMANA_NOMES = ['Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo']


def obter_dia_vencimento():
    """Retorna o dia limite de pagamento mensal dos mensalistas (padrão: dia 15)."""
    raw = Configuracao.get('dia_vencimento_mensalista', str(DEFAULT_DIA_VENCIMENTO))
    try:
        dia = int(str(raw).strip())
        if 1 <= dia <= 28:
            return dia
    except (TypeError, ValueError):
        pass
    return DEFAULT_DIA_VENCIMENTO


def avaliar_status_mensalidade(contrato, mes=None, ano=None, hoje=None, dia_vencimento=None, pagamento=None):
    """
    Avalia a situação da mensalidade de um contrato para (mes, ano):
      - 'pago': já existe pagamento com status 'pago' no mês de referência
      - 'atrasado': não pago e já passou do dia limite (ex.: dia > 15 no mês atual, ou mês passado)
      - 'vence_hoje': não pago e hoje é exatamente o dia limite (dia == 15)
      - 'pendente': não pago e ainda dentro do prazo (dia < 15)

    Retorna dict com:
      status, pago, atrasado, vence_hoje, dias_atraso, dias_restantes, dia_vencimento, pagamento
    """
    hoje = hoje or date.today()
    mes = mes or hoje.month
    ano = ano or hoje.year
    dia_vencimento = dia_vencimento or obter_dia_vencimento()

    pgto = pagamento if pagamento is not None else contrato.mensalidade_mes(mes, ano)
    if pgto and pgto.status == 'pago':
        return {
            'status': 'pago',
            'pago': True,
            'atrasado': False,
            'vence_hoje': False,
            'dias_atraso': 0,
            'dias_restantes': 0,
            'dia_vencimento': dia_vencimento,
            'pagamento': pgto,
        }

    # Verifica atraso comparando com a data limite (ano, mes, dia_vencimento)
    data_limite = date(ano, mes, min(dia_vencimento, 28))
    if hoje > data_limite:
        dias_atraso = (hoje - data_limite).days
        return {
            'status': 'atrasado',
            'pago': False,
            'atrasado': True,
            'vence_hoje': False,
            'dias_atraso': dias_atraso,
            'dias_restantes': 0,
            'dia_vencimento': dia_vencimento,
            'pagamento': pgto,
        }

    if hoje == data_limite:
        return {
            'status': 'vence_hoje',
            'pago': False,
            'atrasado': False,
            'vence_hoje': True,
            'dias_atraso': 0,
            'dias_restantes': 0,
            'dia_vencimento': dia_vencimento,
            'pagamento': pgto,
        }

    dias_restantes = (data_limite - hoje).days
    return {
        'status': 'pendente',
        'pago': False,
        'atrasado': False,
        'vence_hoje': False,
        'dias_atraso': 0,
        'dias_restantes': dias_restantes,
        'dia_vencimento': dia_vencimento,
        'pagamento': pgto,
    }


def listar_alertas_mensalistas(hoje=None):
    """
    Retorna o resumo de mensalistas atrasados e vencendo hoje para exibição
    de banners de alerta na Agenda, Financeiro e menu inferior.
    """
    hoje = hoje or date.today()
    dia_vencimento = obter_dia_vencimento()

    contratos = ContratoMensalista.query.filter(
        ContratoMensalista.cliente_id.isnot(None),
        ContratoMensalista.status == 'ativo',
    ).all()

    atrasados = []
    vencendo_hoje = []
    atrasados_por_cliente = {}
    total_valor_atrasado = 0.0

    for c in contratos:
        info = avaliar_status_mensalidade(
            c, mes=hoje.month, ano=hoje.year, hoje=hoje, dia_vencimento=dia_vencimento
        )
        valor = float(c.plano.valor_mensal) if c.plano else 0.0
        dia_nome = DIAS_SEMANA_NOMES[c.dia_semana] if 0 <= c.dia_semana <= 6 else ''

        item = {
            'contrato': c,
            'cliente': c.cliente,
            'valor': valor,
            'dia_nome': dia_nome,
            'dias_atraso': info['dias_atraso'],
            'status': info['status'],
        }

        if info['atrasado']:
            atrasados.append(item)
            total_valor_atrasado += valor
            atrasados_por_cliente[c.cliente_id] = item
        elif info['vence_hoje']:
            vencendo_hoje.append(item)

    atrasados.sort(key=lambda x: (-x['dias_atraso'], (x['cliente'].nome if x['cliente'] else '')))

    return {
        'dia_vencimento': dia_vencimento,
        'mes': hoje.month,
        'ano': hoje.year,
        'atrasados': atrasados,
        'vencendo_hoje': vencendo_hoje,
        'atrasados_por_cliente': atrasados_por_cliente,
        'total_valor_atrasado': total_valor_atrasado,
    }


def proxima_data_dia_semana(data_base, dia_semana):
    """Retorna a primeira data >= data_base que cai no dia_semana (0=Seg .. 6=Dom)."""
    delta = (dia_semana - data_base.weekday()) % 7
    return data_base + timedelta(days=delta)


def gerar_reservas_contrato(contrato, horizonte_dias=90, consultar_google=True, ja_no_google=False):
    """
    Gera reservas locais de um contrato contínuo (sem data fim) pelos próximos `horizonte_dias`
    (ou até `contrato.data_fim` se informada), fazendo NO MÁXIMO 1 consulta ao banco e
    1 consulta ao Google Agenda para o período inteiro.

    Se `ja_no_google=True`, ignora eventos no Google Agenda que estejam no mesmo horário
    (pois pertencem a este próprio mensalista que já existia lá antes).
    Retorna: (primeira_data, reservas_criadas, datas_conflito)
    """
    hoje = date.today()
    base = contrato.data_inicio or hoje
    primeira_data = proxima_data_dia_semana(base, contrato.dia_semana)

    if contrato.data_fim:
        data_limite = contrato.data_fim
    else:
        data_limite = max(primeira_data, hoje) + timedelta(days=horizonte_dias)

    if data_limite < primeira_data:
        return primeira_data, [], []

    # 1 única consulta ao banco para todo o período
    reservas_existentes = Reserva.query.filter(
        Reserva.data >= primeira_data,
        Reserva.data <= data_limite,
    ).all()

    ativas_por_dia = {}
    ja_tem_cliente_no_dia = set()
    for r in reservas_existentes:
        if r.cliente_id == contrato.cliente_id and r.hora_inicio == contrato.hora_inicio:
            ja_tem_cliente_no_dia.add(r.data)
        if r.status != 'cancelada':
            ativas_por_dia.setdefault(r.data, []).append(para_minutos(r.hora_inicio, r.hora_fim))

    # 1 única consulta ao Google Agenda para todo o período
    eventos_google_por_dia = {}
    if consultar_google:
        try:
            eventos_google_por_dia, status_g, _ = listar_eventos_periodo(primeira_data, data_limite)
            if status_g != 'conectado':
                eventos_google_por_dia = {}
        except Exception as e:
            print(f"Aviso ao consultar Google Agenda na geração de mensalista: {e}")
            eventos_google_por_dia = {}

    c_ini, c_fim = para_minutos(contrato.hora_inicio, contrato.hora_fim)
    pulo = 14 if contrato.frequencia == 'quinzenalista' else 7
    nome_cli = (contrato.cliente.nome if contrato.cliente else '').strip()

    reservas_criadas = []
    datas_conflito = []
    data_atual = primeira_data

    while data_atual <= data_limite:
        if data_atual in ja_tem_cliente_no_dia:
            data_atual += timedelta(days=pulo)
            continue

        tem_conflito = False
        for r_ini, r_fim in ativas_por_dia.get(data_atual, []):
            if intervalos_sobrepoem(c_ini, c_fim, r_ini, r_fim):
                tem_conflito = True
                break

        if not tem_conflito and not ja_no_google:
            for ev in eventos_google_por_dia.get(data_atual, []):
                if intervalos_sobrepoem(c_ini, c_fim, ev['inicio_min'], ev['fim_min']):
                    titulo_ev = ev.get('titulo') or ''
                    desc_ev = (ev.get('descricao') or '').lower()
                    # Ignora se o evento do Google já for deste próprio contrato/cliente (sem acento!)
                    mesmo_horario = (ev['inicio_min'] == c_ini and ev['fim_min'] == c_fim)
                    if (contrato.id and f'contrato #{contrato.id}' in desc_ev) or (
                        mesmo_horario and _nomes_compativeis(nome_cli, titulo_ev)
                    ):
                        continue
                    tem_conflito = True
                    break

        if tem_conflito:
            datas_conflito.append(data_atual.strftime('%d/%m'))
        else:
            nova = Reserva(
                cliente_id=contrato.cliente_id,
                data=data_atual,
                hora_inicio=contrato.hora_inicio,
                hora_fim=contrato.hora_fim,
                tipo=contrato.frequencia or 'mensalista',
                status='confirmada',
            )
            db.session.add(nova)
            reservas_criadas.append(nova)
            ativas_por_dia.setdefault(data_atual, []).append((c_ini, c_fim))

        data_atual += timedelta(days=pulo)

    return primeira_data, reservas_criadas, datas_conflito


def garantir_reservas_contratos_no_periodo(data_inicio, data_fim):
    """
    Garante sob demanda que contratos ativos contínuos (sem data fim) tenham suas reservas
    geradas quando alguém navega na Agenda para meses futuros além da janela inicial de 90 dias.
    Respeita dias já cancelados manualmente.
    """
    hoje = date.today()
    if data_fim < hoje:
        return

    inicio_efetivo = max(data_inicio, hoje)
    contratos_ativos = ContratoMensalista.query.filter(
        ContratoMensalista.status == 'ativo',
        ContratoMensalista.cliente_id.isnot(None),
        ContratoMensalista.data_inicio <= data_fim,
    ).all()

    if not contratos_ativos:
        return

    reservas_periodo = Reserva.query.filter(
        Reserva.data >= inicio_efetivo,
        Reserva.data <= data_fim,
    ).all()

    existentes_cliente = set()
    ativas_por_dia = {}
    for r in reservas_periodo:
        existentes_cliente.add((r.cliente_id, r.data, r.hora_inicio))
        if r.status != 'cancelada':
            ativas_por_dia.setdefault(r.data, []).append(para_minutos(r.hora_inicio, r.hora_fim))

    criou_alguma = False
    for c in contratos_ativos:
        if c.data_fim and c.data_fim < inicio_efetivo:
            continue

        ancora = proxima_data_dia_semana(c.data_inicio or hoje, c.dia_semana)
        pulo = 14 if c.frequencia == 'quinzenalista' else 7
        limite_c = min(data_fim, c.data_fim) if c.data_fim else data_fim

        if ancora > limite_c:
            continue

        if ancora < inicio_efetivo:
            passos = ((inicio_efetivo - ancora).days + pulo - 1) // pulo
            d = ancora + timedelta(days=passos * pulo)
        else:
            d = ancora

        c_ini, c_fim = para_minutos(c.hora_inicio, c.hora_fim)
        while d <= limite_c:
            if (c.cliente_id, d, c.hora_inicio) not in existentes_cliente:
                conflito = any(
                    intervalos_sobrepoem(c_ini, c_fim, r_ini, r_fim)
                    for r_ini, r_fim in ativas_por_dia.get(d, [])
                )
                if not conflito:
                    db.session.add(Reserva(
                        cliente_id=c.cliente_id,
                        data=d,
                        hora_inicio=c.hora_inicio,
                        hora_fim=c.hora_fim,
                        tipo=c.frequencia or 'mensalista',
                        status='confirmada',
                    ))
                    ativas_por_dia.setdefault(d, []).append((c_ini, c_fim))
                    existentes_cliente.add((c.cliente_id, d, c.hora_inicio))
                    criou_alguma = True
            d += timedelta(days=pulo)

    if criou_alguma:
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"Aviso ao estender reservas de mensalistas: {e}")
