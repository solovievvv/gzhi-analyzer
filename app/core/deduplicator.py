"""Удаление подтверждённых повторов между выписками."""
from collections import Counter
from pathlib import Path

from app.core.models import DeduplicatedRow, FolderResult
from app.core.money import cents


def deduplicate_folder(result: FolderResult) -> FolderResult:
    fingerprints = {}
    seen = Counter()
    origins = {}
    possible = set()

    for file in result.files:
        path = Path(file.filepath)
        relative = str(path.relative_to(result.folderpath))
        accounts = {row.account for sheet in file.sheets for row in sheet.transactions + sheet.deposits}
        scope = next(iter(accounts)) if len(accounts) == 1 and None not in accounts else path.parent
        file_key = (scope, file.fingerprint)
        identical = fingerprints.get(file_key) if file.fingerprint else None
        current = Counter()
        current_possible = set()

        for sheet in file.sheets:
            kept = []
            deposits = []
            for index, row in enumerate(sheet.transactions + sheet.deposits):
                if identical:
                    file.deduplicated.append(DeduplicatedRow(row, relative, identical))
                    continue

                amounts = (row.date, cents(row.debit), cents(row.credit))
                if row.date:
                    weak_key = (row.account or path.parent, amounts)
                    current_possible.add(weak_key)
                else:
                    weak_key = None

                if row.date and row.account and row.document_id not in (None, "", "-", "—"):
                    key = (row.account, row.document_id, amounts, " ".join(row.description.casefold().replace(",", ".").split()))
                    current[key] += 1
                    if current[key] <= seen[key]:
                        file.deduplicated.append(DeduplicatedRow(row, relative, origins[key]))
                        continue
                    origins.setdefault(key, relative)

                if weak_key in possible:
                    file.possible_duplicate_count += 1
                if index < len(sheet.transactions):
                    kept.append(row)
                else:
                    deposits.append(row)
            sheet.deposits = deposits
            sheet.transactions = kept

        if file.fingerprint:
            fingerprints.setdefault(file_key, relative)
        for key, count in current.items():
            seen[key] = max(seen[key], count)
        possible.update(current_possible)

    return result
