from app.models import PagamentoItem

FORMAS_VALIDAS = ('pix', 'cartao_credito', 'cartao_debito', 'dinheiro')


def _parse_float_br(raw):
    txt = (raw or '').strip().replace('R$', '').replace(' ', '')
    if not txt:
        return 0.0
    # Trata "1.200,50" e "150,00" e "150.00"
    if ',' in txt and '.' in txt:
        txt = txt.replace('.', '').replace(',', '.')
    else:
        txt = txt.replace(',', '.')
    val = float(txt)
    if val < 0:
        raise ValueError('Valor negativo')
    return round(val, 2)


def extrair_pagamento_misto(form, forma_selecionada, valor_esperado, exigir_soma_exata=True):
    """
    Lê os valores divididos do formulário quando forma_selecionada == 'misto'.

    Retorna: (forma_final, itens: list[tuple[str, float]], erro: str | None)
    """
    forma = (forma_selecionada or 'pix').strip().lower()

    if forma != 'misto':
        if forma not in FORMAS_VALIDAS:
            forma = 'pix'
        return forma, [(forma, round(float(valor_esperado), 2))], None

    itens = []
    soma = 0.0
    for f in FORMAS_VALIDAS:
        try:
            v = _parse_float_br(form.get(f'valor_{f}', ''))
        except ValueError:
            return None, [], 'Informe apenas números válidos nos valores do pagamento dividido.'
        if v > 0:
            itens.append((f, v))
            soma += v

    soma = round(soma, 2)
    valor_alvo = round(float(valor_esperado), 2)

    if not itens:
        if not exigir_soma_exata:
            # Ex.: reserva marcada como Pendente ainda sem saber como será paga depois
            return 'misto', [], None
        return None, [], 'No pagamento misto, informe o valor em pelo menos uma forma de pagamento.'

    if exigir_soma_exata and abs(soma - valor_alvo) > 0.01:
        soma_txt = f"R$ {soma:.2f}".replace('.', ',')
        alvo_txt = f"R$ {valor_alvo:.2f}".replace('.', ',')
        return None, [], f'A soma das formas ({soma_txt}) precisa bater com o valor total ({alvo_txt}).'

    # Se o usuário escolheu "Misto" mas preencheu apenas 1 forma, simplifica para ela
    if len(itens) == 1:
        return itens[0][0], itens, None

    return 'misto', itens, None


def aplicar_itens_pagamento(pagamento, forma_final, itens):
    """Substitui os itens detalhados de um Pagamento e atualiza sua forma principal."""
    pagamento.forma = forma_final
    pagamento.itens.clear()
    for f, v in itens:
        if v > 0:
            pagamento.itens.append(PagamentoItem(forma=f, valor=v))
