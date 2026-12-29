"""Назначения платежей и взаимоисключающие причины исключения из взносов."""
import re

_PAYMENT_SHARE = re.compile(r"\d+\s*(?:%(?!%)|процент(?:ов|а)?\b)")
_INTEREST = re.compile(
    r"\bпроцент(?:ы|ов|ам|ами|а|у|ные|ных)?\b|\bпроц\.|%%|"
    r"(?:выплат\w*|уплачен\w*|начисл\w*|перечислен\w*)\s*%|%\s*по\s+(?:дог|счет|вклад|депоз)"
)
_DEPOSIT = re.compile(r"\b(?:вклад\w*|депозит\w*|депоз\.|вкл\.\s*(?:по|дог))")
_RETURN = re.compile(r"\b(?:возврат\w*|возвр\.|возвращ\w*|возмещени\w* ошибочно|сторно ошибочн\w*)")


def is_interest(description):
    text = description.casefold().replace("ё", "е")
    return bool(_INTEREST.search(_PAYMENT_SHARE.sub(" ", text)))


def is_deposit_transfer(description):
    return bool(_DEPOSIT.search(description.casefold())) and not is_interest(description)


def exclusion(text):
    text = text.casefold()
    if is_interest(text):
        return "Проценты"
    if _DEPOSIT.search(text):
        return "Депозит / вклад"
    if _RETURN.search(text):
        return "Возврат"
    return ""


_CAPITAL = re.compile(r"\bкап(?:итальн\w*\s+|[., -]*)рем(?:онт\w*|[.,])")
_OTHER = re.compile(r"\b(?:комисси\w*|взнос\w*|возврат\w*|текущ\w* ремонт\w*|штраф\w*|налог\b)")
_WORK = re.compile(r"ремонт|работ|подряд|догов|\bдог\.|материал|замен|монтаж|межпанельн|\bаванс|\bоплат")
_ACT = re.compile(r"\b[кk][сc]\s*[-–—№]?\s*2\b")


def mentions_act(text):
    return bool(_ACT.search(text.casefold()))


def repair_decision(text, debit, plan):
    text = text.casefold()
    explicit = bool(_CAPITAL.search(text)) and not _OTHER.search(text)
    act = mentions_act(text)
    if plan is not None and plan > 0:
        qualifies = debit * 10 >= plan * 3
        reason = "По плану ≥ 30%" if qualifies else "По плану < 30%"
        check = (explicit and not qualifies) or (qualifies and bool(_OTHER.search(text)))
        if check:
            reason += " · конфликт с назначением"
    else:
        qualifies = explicit
        reason = "По назначению" if explicit else "Нет явного указания на капремонт"
        check = not explicit and (not text or bool(_WORK.search(text))) and "комисси" not in text
    if act:
        reason += " · упоминание КС-2"
    return qualifies, reason, check or act
