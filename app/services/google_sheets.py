import os
import re
from datetime import date, datetime
from flask import has_app_context
from google.oauth2 import service_account
from googleapiclient.discovery import build
from app.services.google_calendar import get_credentials_path

SCOPES_SHEETS = ['https://www.googleapis.com/auth/spreadsheets']

ABA_RESUMO = 'Resumo Financeiro'
ABA_AVULSOS = 'Avulsos'
ABA_MENSALISTAS = 'Mensalistas'

DIAS_SEMANA_PLURAL = [
    'SEGUNDAS', 'TERÇAS', 'QUARTAS', 'QUINTAS', 'SEXTAS', 'SÁBADOS', 'DOMINGOS'
]
DIAS_SEMANA_SINGULAR = [
    'Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo'
]

CABECALHO_AVULSOS = [
    'ID Reserva',          # A (0)
    'Mês/Ano',             # B (1)
    'Data',                # C (2)
    'Dia da Semana',       # D (3)
    'Hora Início',         # E (4)
    'Hora Fim',            # F (5)
    'Cliente/Responsável', # G (6)
    'Contato (WhatsApp)',  # H (7)
    'Valor (R$)',          # I (8)
    'Status Pagamento',    # J (9)
    'Data Pagamento',      # K (10)
    'Método de Pagamento', # L (11)
    'PIX (R$)',            # M (12)
    'Crédito (R$)',        # N (13)
    'Débito (R$)',         # O (14)
    'Dinheiro (R$)',       # P (15)
    'Status Reserva',      # Q (16)
    'Lançado/Baixado por', # R (17)
    'Observações',         # S (18)
]

CABECALHO_MENSALISTAS = [
    'ID Ref',              # A (0)
    'Mês/Ano',             # B (1)
    'Frequência',          # C (2)
    'Dia da Semana',       # D (3)
    'Hora Início',         # E (4)
    'Hora Fim',            # F (5)
    'Cliente/Responsável', # G (6)
    'Contato (WhatsApp)',  # H (7)
    'Plano',               # I (8)
    'Valor (R$)',          # J (9)
    'Status Pagamento',    # K (10)
    'Data Pagamento',      # L (11)
    'Método de Pagamento', # M (12)
    'PIX (R$)',            # N (13)
    'Crédito (R$)',        # O (14)
    'Débito (R$)',         # P (15)
    'Dinheiro (R$)',       # Q (16)
    'Contrato Assinado',   # R (17)
    'Observações',         # S (18)
]


def extrair_spreadsheet_id(valor):
    """Aceita tanto o link completo do Google Sheets quanto apenas o ID."""
    raw = (valor or '').strip()
    if not raw:
        return ''
    m = re.search(r'/spreadsheets/d/([a-zA-Z0-9-_]+)', raw)
    if m:
        return m.group(1)
    return raw


def get_configured_sheet_id():
    if has_app_context():
        try:
            from app.models import Configuracao
            val = Configuracao.get('google_sheet_id')
            if val and val.strip():
                return extrair_spreadsheet_id(val)
        except Exception:
            pass
    return extrair_spreadsheet_id(os.environ.get('GOOGLE_SHEET_ID', ''))


def get_sheets_service():
    key_path = get_credentials_path()
    if not os.path.exists(key_path):
        return None
    creds = service_account.Credentials.from_service_account_file(key_path, scopes=SCOPES_SHEETS)
    return build('sheets', 'v4', credentials=creds, cache_discovery=False)


def _cor_rgb(r, g, b):
    return {'red': r / 255.0, 'green': g / 255.0, 'blue': b / 255.0}


def garantir_estrutura_planilha(service, spreadsheet_id, atualizar_resumo=False):
    """
    Garante que as abas 'Resumo Financeiro', 'Avulsos' e 'Mensalistas' existam
    com cabeçalhos, colunas por forma de pagamento, formatação visual profissional,
    moeda R$ e formatação condicional, preservando intactas outras abas existentes.
    """
    meta = service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    locale = (meta.get('properties', {}).get('locale') or 'pt_BR').lower()
    sep = ';' if locale.startswith(('pt', 'es', 'fr', 'de', 'it', 'nl', 'ru', 'pl')) else ','

    abas_existentes = {
        s['properties']['title']: s['properties']['sheetId']
        for s in meta.get('sheets', [])
    }

    requests_criacao = []
    abas_criadas = []
    for idx_aba, nome_aba in enumerate((ABA_RESUMO, ABA_AVULSOS, ABA_MENSALISTAS)):
        if nome_aba not in abas_existentes:
            abas_criadas.append(nome_aba)
            requests_criacao.append({
                'addSheet': {
                    'properties': {
                        'title': nome_aba,
                        'index': idx_aba,
                        'gridProperties': {'rowCount': 1000, 'columnCount': 20},
                    }
                }
            })

    if requests_criacao:
        resp_add = service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={'requests': requests_criacao},
        ).execute()
        for reply in resp_add.get('replies', []):
            props = reply.get('addSheet', {}).get('properties')
            if props:
                abas_existentes[props['title']] = props['sheetId']

    # Garante que Avulsos e Mensalistas tenham pelo menos 20 colunas antes de escrever/formatar
    reqs_colunas = []
    for nome_aba in (ABA_AVULSOS, ABA_MENSALISTAS):
        sid = abas_existentes.get(nome_aba)
        if sid is not None:
            reqs_colunas.append({
                'updateSheetProperties': {
                    'properties': {'sheetId': sid, 'gridProperties': {'columnCount': 20}},
                    'fields': 'gridProperties.columnCount',
                }
            })
    if reqs_colunas and (abas_criadas or atualizar_resumo):
        try:
            service.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={'requests': reqs_colunas},
            ).execute()
        except Exception as e:
            print(f"Aviso ao ajustar quantidade de colunas: {e}")

    # Cabeçalhos das abas de dados
    for nome_aba, cabecalho in ((ABA_AVULSOS, CABECALHO_AVULSOS), (ABA_MENSALISTAS, CABECALHO_MENSALISTAS)):
        if nome_aba in abas_criadas or atualizar_resumo:
            service.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=f"'{nome_aba}'!A1",
                valueInputOption='USER_ENTERED',
                body={'values': [cabecalho]},
            ).execute()

    # Aba Resumo Financeiro com fórmulas automáticas (somando colunas individuais de forma de pagamento)
    if ABA_RESUMO in abas_criadas or atualizar_resumo:
        ano_atual = date.today().year
        mes_atual_ref = f"{ano_atual}-{date.today().month:02d}"
        meses_nomes = [
            'Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
            'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro',
        ]

        linhas_resumo = [
            ['ARENA PALHETE — RESUMO FINANCEIRO AUTOMÁTICO', '', '', '', '', ''],
            ['Mês em Destaque (AAAA-MM):', mes_atual_ref, '', 'Atualizado automaticamente pelo Sistema Arena Palhete', '', ''],
            ['', '', '', '', '', ''],
            ['INDICADORES DO MÊS EM DESTAQUE', 'Avulsos (R$)', 'Mensalistas (R$)', 'Total Geral (R$)', 'Qtd. Itens', ''],
            [
                'Recebido (Pago)',
                f'=SUMIFS(Avulsos!I:I{sep} Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pago")',
                f'=SUMIFS(Mensalistas!J:J{sep} Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pago")',
                '=B5+C5',
                f'=COUNTIFS(Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pago")+COUNTIFS(Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pago")',
                '',
            ],
            [
                'A Receber (Pendente)',
                f'=SUMIFS(Avulsos!I:I{sep} Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pendente")',
                f'=SUMIFS(Mensalistas!J:J{sep} Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pendente")+SUMIFS(Mensalistas!J:J{sep} Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Atrasado")',
                '=B6+C6',
                f'=COUNTIFS(Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pendente")+COUNTIFS(Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pendente")+COUNTIFS(Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Atrasado")',
                '',
            ],
            [
                'Total Previsto (Pago + Pendente)',
                '=B5+B6',
                '=C5+C6',
                '=D5+D6',
                '=E5+E6',
                '',
            ],
            ['', '', '', '', '', ''],
            ['RECEBIDO NO MÊS POR FORMA DE PAGAMENTO', 'Avulsos (R$)', 'Mensalistas (R$)', 'Total (R$)', '', ''],
            [
                'PIX',
                f'=SUMIFS(Avulsos!M:M{sep} Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pago")',
                f'=SUMIFS(Mensalistas!N:N{sep} Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pago")',
                '=B10+C10',
                '',
                '',
            ],
            [
                'Cartão Crédito',
                f'=SUMIFS(Avulsos!N:N{sep} Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pago")',
                f'=SUMIFS(Mensalistas!O:O{sep} Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pago")',
                '=B11+C11',
                '',
                '',
            ],
            [
                'Cartão Débito',
                f'=SUMIFS(Avulsos!O:O{sep} Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pago")',
                f'=SUMIFS(Mensalistas!P:P{sep} Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pago")',
                '=B12+C12',
                '',
                '',
            ],
            [
                'Dinheiro',
                f'=SUMIFS(Avulsos!P:P{sep} Avulsos!B:B{sep} $B$2{sep} Avulsos!J:J{sep} "Pago")',
                f'=SUMIFS(Mensalistas!Q:Q{sep} Mensalistas!B:B{sep} $B$2{sep} Mensalistas!K:K{sep} "Pago")',
                '=B13+C13',
                '',
                '',
            ],
            ['', '', '', '', '', ''],
            [f'EVOLUÇÃO MENSAL ({ano_atual})', 'Ref.', 'Avulsos Pagos (R$)', 'Mensalistas Pagos (R$)', 'Total Recebido (R$)', 'Pendente (R$)'],
        ]

        for idx, nome_mes in enumerate(meses_nomes, start=1):
            linha_num = 15 + idx
            ref_mes = f"{ano_atual}-{idx:02d}"
            linhas_resumo.append([
                nome_mes,
                ref_mes,
                f'=SUMIFS(Avulsos!I:I{sep} Avulsos!B:B{sep} B{linha_num}{sep} Avulsos!J:J{sep} "Pago")',
                f'=SUMIFS(Mensalistas!J:J{sep} Mensalistas!B:B{sep} B{linha_num}{sep} Mensalistas!K:K{sep} "Pago")',
                f'=C{linha_num}+D{linha_num}',
                f'=SUMIFS(Avulsos!I:I{sep} Avulsos!B:B{sep} B{linha_num}{sep} Avulsos!J:J{sep} "Pendente")+SUMIFS(Mensalistas!J:J{sep} Mensalistas!B:B{sep} B{linha_num}{sep} Mensalistas!K:K{sep} "Pendente")+SUMIFS(Mensalistas!J:J{sep} Mensalistas!B:B{sep} B{linha_num}{sep} Mensalistas!K:K{sep} "Atrasado")',
            ])

        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{ABA_RESUMO}'!A1",
            valueInputOption='USER_ENTERED',
            body={'values': linhas_resumo},
        ).execute()

    if abas_criadas or atualizar_resumo:
        _aplicar_formatacao_visual(service, spreadsheet_id, abas_existentes)

    return abas_existentes


def _aplicar_formatacao_visual(service, spreadsheet_id, abas_ids):
    vinho = _cor_rgb(139, 0, 0)
    branco = _cor_rgb(255, 255, 255)
    cinza_escuro = _cor_rgb(45, 45, 45)
    cinza_claro = _cor_rgb(245, 245, 245)
    verde_bg = _cor_rgb(230, 244, 234)
    verde_txt = _cor_rgb(19, 115, 51)
    laranja_bg = _cor_rgb(254, 247, 224)
    laranja_txt = _cor_rgb(176, 96, 0)
    vermelho_bg = _cor_rgb(252, 232, 230)
    vermelho_txt = _cor_rgb(165, 14, 14)

    reqs = []

    # 1. Estilização das abas Avulsos e Mensalistas
    # (nome_aba, num_cols, col_valor_idx, col_status_idx, col_formas_ini, col_formas_fim)
    for nome_aba, num_cols, col_valor_idx, col_status_idx, f_ini, f_fim in (
        (ABA_AVULSOS, len(CABECALHO_AVULSOS), 8, 9, 12, 16),       # I=Valor, J=Status, M..P=Formas
        (ABA_MENSALISTAS, len(CABECALHO_MENSALISTAS), 9, 10, 13, 17),  # J=Valor, K=Status, N..Q=Formas
    ):
        sid = abas_ids.get(nome_aba)
        if sid is None:
            continue

        reqs.append({
            'updateSheetProperties': {
                'properties': {'sheetId': sid, 'gridProperties': {'frozenRowCount': 1}},
                'fields': 'gridProperties.frozenRowCount',
            }
        })
        reqs.append({
            'repeatCell': {
                'range': {'sheetId': sid, 'startRowIndex': 0, 'endRowIndex': 1, 'startColumnIndex': 0, 'endColumnIndex': num_cols},
                'cell': {
                    'userEnteredFormat': {
                        'backgroundColor': vinho,
                        'horizontalAlignment': 'CENTER',
                        'verticalAlignment': 'MIDDLE',
                        'textFormat': {'foregroundColor': branco, 'bold': True, 'fontSize': 10},
                    }
                },
                'fields': 'userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,verticalAlignment)',
            }
        })
        # Formato Moeda (R$) na coluna Valor Total e nas 4 colunas de Forma de Pagamento
        for c_ini, c_fim in ((col_valor_idx, col_valor_idx + 1), (f_ini, f_fim)):
            reqs.append({
                'repeatCell': {
                    'range': {'sheetId': sid, 'startRowIndex': 1, 'endRowIndex': 1000, 'startColumnIndex': c_ini, 'endColumnIndex': c_fim},
                    'cell': {'userEnteredFormat': {'numberFormat': {'type': 'CURRENCY', 'pattern': '"R$ "#,##0.00'}}},
                    'fields': 'userEnteredFormat.numberFormat',
                }
            })
        for texto, bg, fg in (
            ('Pago', verde_bg, verde_txt),
            ('Pendente', laranja_bg, laranja_txt),
            ('Atrasado', vermelho_bg, vermelho_txt),
            ('Cancelada', vermelho_bg, vermelho_txt),
        ):
            reqs.append({
                'addConditionalFormatRule': {
                    'rule': {
                        'ranges': [{
                            'sheetId': sid,
                            'startRowIndex': 1,
                            'endRowIndex': 1000,
                            'startColumnIndex': col_status_idx,
                            'endColumnIndex': col_status_idx + 1,
                        }],
                        'booleanRule': {
                            'condition': {'type': 'TEXT_EQ', 'values': [{'userEnteredValue': texto}]},
                            'format': {'backgroundColor': bg, 'textFormat': {'foregroundColor': fg, 'bold': True}},
                        },
                    },
                    'index': 0,
                }
            })
        reqs.append({
            'autoResizeDimensions': {
                'dimensions': {'sheetId': sid, 'dimension': 'COLUMNS', 'startIndex': 0, 'endIndex': num_cols}
            }
        })

    # 2. Estilização da aba Resumo Financeiro
    sid_res = abas_ids.get(ABA_RESUMO)
    if sid_res is not None:
        reqs.append({
            'repeatCell': {
                'range': {'sheetId': sid_res, 'startRowIndex': 0, 'endRowIndex': 1, 'startColumnIndex': 0, 'endColumnIndex': 6},
                'cell': {
                    'userEnteredFormat': {
                        'backgroundColor': vinho,
                        'textFormat': {'foregroundColor': branco, 'bold': True, 'fontSize': 13},
                    }
                },
                'fields': 'userEnteredFormat(backgroundColor,textFormat)',
            }
        })
        reqs.append({
            'repeatCell': {
                'range': {'sheetId': sid_res, 'startRowIndex': 1, 'endRowIndex': 2, 'startColumnIndex': 0, 'endColumnIndex': 2},
                'cell': {
                    'userEnteredFormat': {
                        'backgroundColor': laranja_bg,
                        'textFormat': {'bold': True, 'fontSize': 10},
                    }
                },
                'fields': 'userEnteredFormat(backgroundColor,textFormat)',
            }
        })
        for row_idx in (3, 8, 14):
            reqs.append({
                'repeatCell': {
                    'range': {'sheetId': sid_res, 'startRowIndex': row_idx, 'endRowIndex': row_idx + 1, 'startColumnIndex': 0, 'endColumnIndex': 6},
                    'cell': {
                        'userEnteredFormat': {
                            'backgroundColor': cinza_escuro,
                            'textFormat': {'foregroundColor': branco, 'bold': True, 'fontSize': 10},
                        }
                    },
                    'fields': 'userEnteredFormat(backgroundColor,textFormat)',
                }
            })
        reqs.append({
            'repeatCell': {
                'range': {'sheetId': sid_res, 'startRowIndex': 6, 'endRowIndex': 7, 'startColumnIndex': 0, 'endColumnIndex': 5},
                'cell': {
                    'userEnteredFormat': {
                        'backgroundColor': cinza_claro,
                        'textFormat': {'bold': True},
                    }
                },
                'fields': 'userEnteredFormat(backgroundColor,textFormat)',
            }
        })
        for r1, r2, c1, c2 in ((4, 7, 1, 4), (9, 13, 1, 4), (15, 27, 2, 6)):
            reqs.append({
                'repeatCell': {
                    'range': {'sheetId': sid_res, 'startRowIndex': r1, 'endRowIndex': r2, 'startColumnIndex': c1, 'endColumnIndex': c2},
                    'cell': {'userEnteredFormat': {'numberFormat': {'type': 'CURRENCY', 'pattern': '"R$ "#,##0.00'}}},
                    'fields': 'userEnteredFormat.numberFormat',
                }
            })
        reqs.append({
            'autoResizeDimensions': {
                'dimensions': {'sheetId': sid_res, 'dimension': 'COLUMNS', 'startIndex': 0, 'endIndex': 6}
            }
        })

    if reqs:
        try:
            service.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={'requests': reqs},
            ).execute()
        except Exception as e:
            print(f"Aviso ao aplicar formatação visual no Google Sheets: {e}")


def _upsert_linha(service, spreadsheet_id, nome_aba, chave_id, valores_linha):
    """Atualiza a linha cujo valor na coluna A seja igual a chave_id, ou adiciona no final."""
    resp = service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"'{nome_aba}'!A:A",
    ).execute()
    coluna_a = resp.get('values', [])

    linha_encontrada = None
    chave_str = str(chave_id)
    for idx, row in enumerate(coluna_a, start=1):
        if idx == 1:
            continue
        if row and str(row[0]).strip() == chave_str:
            linha_encontrada = idx
            break

    if linha_encontrada:
        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{nome_aba}'!A{linha_encontrada}",
            valueInputOption='USER_ENTERED',
            body={'values': [valores_linha]},
        ).execute()
    else:
        service.spreadsheets().values().append(
            spreadsheetId=spreadsheet_id,
            range=f"'{nome_aba}'!A1",
            valueInputOption='USER_ENTERED',
            insertDataOption='INSERT_ROWS',
            body={'values': [valores_linha]},
        ).execute()


def _montar_linha_avulso(reserva, usuario_nome=''):
    pgto = reserva.pagamento
    cli = reserva.cliente

    if reserva.status == 'cancelada':
        status_pgto_txt = 'Cancelada'
    elif pgto and pgto.status == 'pago':
        status_pgto_txt = 'Pago'
    else:
        status_pgto_txt = 'Pendente'

    data_pgto_txt = ''
    por_forma = {'pix': 0.0, 'cartao_credito': 0.0, 'cartao_debito': 0.0, 'dinheiro': 0.0}
    metodo_txt = pgto.resumo_formas() if pgto else ''

    if status_pgto_txt == 'Pago' and pgto:
        dt_ref = pgto.criado_em if pgto.criado_em else datetime.now()
        data_pgto_txt = dt_ref.strftime('%d/%m/%Y')
        por_forma = pgto.valores_por_forma()

    return [
        f"R-{reserva.id}",
        f"{reserva.data.year}-{reserva.data.month:02d}",
        reserva.data.strftime('%d/%m/%Y'),
        DIAS_SEMANA_SINGULAR[reserva.data.weekday()],
        reserva.hora_inicio.strftime('%H:%M'),
        reserva.hora_fim.strftime('%H:%M'),
        cli.nome if cli else 'N/A',
        cli.telefone if cli else '',
        float(pgto.valor) if pgto else 0.0,
        status_pgto_txt,
        data_pgto_txt,
        metodo_txt,
        por_forma['pix'],
        por_forma['cartao_credito'],
        por_forma['cartao_debito'],
        por_forma['dinheiro'],
        reserva.status.capitalize(),
        usuario_nome or '',
        reserva.observacoes or '',
    ]


def _montar_linha_mensalista(contrato, mes, ano, pagamento=None, usuario_nome=''):
    cli = contrato.cliente
    plano = contrato.plano
    mes_ref = f"{ano}-{mes:02d}"
    pgto = pagamento if pagamento is not None else contrato.mensalidade_mes(mes, ano)

    por_forma = {'pix': 0.0, 'cartao_credito': 0.0, 'cartao_debito': 0.0, 'dinheiro': 0.0}

    if pgto and pgto.status == 'pago':
        status_pgto = 'Pago'
        data_pgto = pgto.criado_em.strftime('%d/%m/%Y') if pgto.criado_em else date.today().strftime('%d/%m/%Y')
        forma_txt = pgto.resumo_formas()
        valor = float(pgto.valor)
        por_forma = pgto.valores_por_forma()
    else:
        from app.services.mensalidades import avaliar_status_mensalidade
        info_mens = avaliar_status_mensalidade(contrato, mes=mes, ano=ano, pagamento=pgto)
        status_pgto = 'Atrasado' if info_mens['atrasado'] else 'Pendente'
        data_pgto = ''
        forma_txt = ''
        valor = float(plano.valor_mensal) if plano else 0.0

    dia_txt = DIAS_SEMANA_PLURAL[contrato.dia_semana] if 0 <= contrato.dia_semana <= 6 else ''
    tem_doc = 'Sim' if contrato.documentos else 'Não'
    obs = f'Atualizado por {usuario_nome}' if usuario_nome else (f'Contrato {contrato.status}' if contrato.status != 'ativo' else '')

    return [
        f"M-{contrato.id}-{mes_ref}",
        mes_ref,
        (contrato.frequencia or 'mensalista').capitalize(),
        dia_txt,
        contrato.hora_inicio.strftime('%H:%M') if contrato.hora_inicio else '',
        contrato.hora_fim.strftime('%H:%M') if contrato.hora_fim else '',
        cli.nome if cli else 'N/A',
        cli.telefone if cli else '',
        plano.nome if plano else '',
        valor,
        status_pgto,
        data_pgto,
        forma_txt,
        por_forma['pix'],
        por_forma['cartao_credito'],
        por_forma['cartao_debito'],
        por_forma['dinheiro'],
        tem_doc,
        obs,
    ]


def sincronizar_reserva_avulsa(reserva, usuario_nome=''):
    """Envia ou atualiza uma reserva avulsa na aba 'Avulsos' da planilha Google."""
    spreadsheet_id = get_configured_sheet_id()
    if not spreadsheet_id or reserva.tipo != 'avulso':
        return False

    try:
        service = get_sheets_service()
        if not service:
            return False
        garantir_estrutura_planilha(service, spreadsheet_id, atualizar_resumo=False)
        linha = _montar_linha_avulso(reserva, usuario_nome=usuario_nome)
        _upsert_linha(service, spreadsheet_id, ABA_AVULSOS, f"R-{reserva.id}", linha)
        return True
    except Exception as e:
        print(f"Erro ao sincronizar reserva avulsa no Google Sheets: {e}")
        return False


def sincronizar_mensalista_mes(contrato, mes=None, ano=None, pagamento=None, usuario_nome=''):
    """Envia ou atualiza o status mensal de um contrato na aba 'Mensalistas' da planilha Google."""
    spreadsheet_id = get_configured_sheet_id()
    if not spreadsheet_id:
        return False

    hoje = date.today()
    mes = mes or hoje.month
    ano = ano or hoje.year

    try:
        service = get_sheets_service()
        if not service:
            return False
        garantir_estrutura_planilha(service, spreadsheet_id, atualizar_resumo=False)
        linha = _montar_linha_mensalista(contrato, mes, ano, pagamento=pagamento, usuario_nome=usuario_nome)
        _upsert_linha(service, spreadsheet_id, ABA_MENSALISTAS, f"M-{contrato.id}-{ano}-{mes:02d}", linha)
        return True
    except Exception as e:
        print(f"Erro ao sincronizar mensalista no Google Sheets: {e}")
        return False


def sincronizar_tudo_planilha(usuario_nome=''):
    """
    Cria/atualiza toda a estrutura da planilha ('Resumo Financeiro', 'Avulsos', 'Mensalistas')
    e sincroniza todo o histórico de reservas avulsas e mensalistas do banco de dados.
    Retorna (sucesso: bool, mensagem: str).
    """
    spreadsheet_id = get_configured_sheet_id()
    if not spreadsheet_id:
        return False, 'Informe primeiro o link ou ID da planilha do Google em Ajustes.'

    key_path = get_credentials_path()
    if not os.path.exists(key_path):
        return False, 'Arquivo credenciais_google.json não encontrado na raiz do projeto.'

    try:
        service = get_sheets_service()
        if not service:
            return False, 'Não foi possível autenticar com credenciais_google.json.'

        from app.models import Reserva, ContratoMensalista, Pagamento

        garantir_estrutura_planilha(service, spreadsheet_id, atualizar_resumo=True)

        # 1. Monta todas as reservas avulsas ordenadas por data desc
        reservas_avulsas = (
            Reserva.query.filter_by(tipo='avulso')
            .order_by(Reserva.data.desc(), Reserva.hora_inicio.desc())
            .all()
        )
        linhas_avulsos = [CABECALHO_AVULSOS] + [
            _montar_linha_avulso(r, usuario_nome=usuario_nome) for r in reservas_avulsas
        ]

        service.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id,
            range=f"'{ABA_AVULSOS}'!A:S",
        ).execute()
        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{ABA_AVULSOS}'!A1",
            valueInputOption='USER_ENTERED',
            body={'values': linhas_avulsos},
        ).execute()

        # 2. Monta mensalistas: mês atual de todos os contratos ativos + histórico de mensalidades pagas
        hoje = date.today()
        chaves_enviadas = set()
        linhas_mensalistas = [CABECALHO_MENSALISTAS]

        contratos_ativos = ContratoMensalista.query.filter_by(status='ativo').all()
        for c in contratos_ativos:
            chave = (c.id, hoje.year, hoje.month)
            chaves_enviadas.add(chave)
            linhas_mensalistas.append(_montar_linha_mensalista(c, hoje.month, hoje.year, usuario_nome=usuario_nome))

        pgtos_mensais = (
            Pagamento.query.filter_by(tipo='mensalidade')
            .order_by(Pagamento.mes_referencia.desc(), Pagamento.criado_em.desc())
            .all()
        )
        for p in pgtos_mensais:
            if not p.contrato or not p.mes_referencia or '-' not in p.mes_referencia:
                continue
            try:
                ano_p, mes_p = map(int, p.mes_referencia.split('-')[:2])
            except ValueError:
                continue
            chave = (p.contrato_id, ano_p, mes_p)
            if chave in chaves_enviadas:
                continue
            chaves_enviadas.add(chave)
            linhas_mensalistas.append(_montar_linha_mensalista(p.contrato, mes_p, ano_p, pagamento=p, usuario_nome=usuario_nome))

        service.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id,
            range=f"'{ABA_MENSALISTAS}'!A:S",
        ).execute()
        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{ABA_MENSALISTAS}'!A1",
            valueInputOption='USER_ENTERED',
            body={'values': linhas_mensalistas},
        ).execute()

        qtd_av = len(linhas_avulsos) - 1
        qtd_mn = len(linhas_mensalistas) - 1
        return True, f'Planilha atualizada com sucesso! ({qtd_av} avulso(s) e {qtd_mn} registro(s) de mensalistas sincronizados.)'

    except Exception as e:
        erro_txt = str(e)
        if '403' in erro_txt or 'PERMISSION_DENIED' in erro_txt:
            return False, (
                'Sem permissão na planilha ou Google Sheets API desativada. '
                'Verifique se a Google Sheets API está ativada no Google Cloud e se a planilha foi compartilhada como Editor com robo-agenda@arena-palhete.iam.gserviceaccount.com.'
            )
        if '404' in erro_txt:
            return False, 'Planilha não encontrada. Confira se o link ou ID está correto.'
        return False, f'Erro ao sincronizar planilha: {erro_txt}'
