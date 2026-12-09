from datetime import date
from app.models import Configuracao, ContratoMensalista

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
