"""A new version of a long file as edits, so that a worker does not have to write the whole file again.

The worker answers with one or more blocks:
    <<<<<<< FIND
    exact existing lines
    =======
    new lines
    >>>>>>> END
Each FIND names whole lines that occur exactly once in the version the worker was shown. Only line ends and spaces at the
end of a line may differ. The result is a complete file and goes through every check a complete answer goes through."""
import re

LONG = 12000          # characters from which a new version is asked for as edits
SHORT = 40000         # after edits that did not fit, a file up to this size is asked for in full
START, MIDDLE, END = '<<<<<<< FIND', '=======', '>>>>>>> END'
MARK = re.compile(r'^<<<<<<< FIND[ \t]*\r?$', re.M)


def wanted(t, prior):
    """Whether the next answer should be edits of this version."""
    return bool(prior) and len(prior) > LONG and not (misfit(t) and len(prior) <= SHORT)


def misfit(t):
    """Edits did not fit since the file was last sent back. A new wish starts afresh."""
    return t.get('edits_failed') == t.get('revision_base', 0)


def request(path):
    """What the worker is told instead of 'return the entire file'."""
    return ('This file is long, so this counts instead of the first line of this request: do not write all of it again. Answer only with the places that change, each as one block:\n'
            f'{START}\nexact existing lines\n{MIDDLE}\nnew lines\n{END}\n'
            f'The lines under FIND must be whole lines copied from {path} as shown above, and must occur exactly once in it. Add a line before or after when they occur more often. '
            'Blocks must not overlap. To add something, repeat an existing line and put the new lines beside it. Keep everything else as it is. '
            'The complete file, without blocks, is allowed too.')


def present(content):
    return bool(MARK.search(content))


def _blocks(content):
    """[lines between FIND and END] in order. Text around the blocks is ignored."""
    out, block = [], None
    for line in content.replace('\r\n', '\n').split('\n'):
        mark = line.rstrip()
        if mark == START:
            _need(block is None, len(out)+1, f'has no {END} line')
            block = []
        elif mark == END and block is not None:
            out.append(block)
            block = None
        elif block is not None:
            block.append(line)
    _need(block is None, len(out)+1, f'has no {END} line')
    return out


def _need(ok, number, why):
    if not ok:
        from .auto import Rejected
        raise Rejected(f'Edit {number} {why}. Nothing was changed')


def _places(old, find):
    """Where these lines occur: as they are, else without the spaces at the end of each line."""
    for clean in (lambda x: x, str.rstrip):
        want, have = [clean(x) for x in find], [clean(x) for x in old]
        found = [i for i in range(len(have)-len(want)+1) if have[i] == want[0] and have[i:i+len(want)] == want]
        if found:
            return found
    return []


def _quote(find):
    """The first line of a block, for the reason. Left out when it looks like a key."""
    from .context import safe
    line = ' '.join(next((x for x in find if x.strip()), '').split())[:70]
    try:
        return f' (it starts with: {safe(line)})' if line.isprintable() else ''
    except ValueError:
        return ''


def apply(prior, content):
    """The complete new file. Raises auto.Rejected with the first block that does not fit."""
    rows = re.findall(r'([^\n]*?)(\r?\n|\Z)', prior)
    rows = rows[:-1] if len(rows) > 1 and rows[-1] == ('', '') else rows           # the empty match at the end
    old = [text for text, _ in rows]
    changes = []
    for n, block in enumerate(_blocks(content), 1):
        cuts = [i for i, x in enumerate(block) if x.rstrip() == MIDDLE]
        _need(cuts, n, f'has no {MIDDLE} line')
        best = None
        for cut in reversed(cuts):                      # the file itself may hold such a line, so the longest FIND that fits counts
            find = block[:cut]
            if not any(x.strip() for x in find):
                continue
            found = _places(old, find)
            if len(found) == 1:
                best = (found[0], found[0]+cut, block[cut+1:])
                break
            best = max(best or 0, len(found))
        _need(best is not None, n, 'has no lines under FIND')
        first = _quote(block[:cuts[0]])
        _need(type(best) is tuple, n, f'does not fit: its FIND lines occur {best} times in the file, not once{first}')
        _need(all(best[1] <= a or b <= best[0] for a, b, _ in changes), n, 'changes lines that an earlier edit already changes'+first)
        changes.append(best)
    for a, b, new in sorted(changes, key=lambda c: c[0], reverse=True):
        end, last = rows[a][1] or (rows[a-1][1] if a else '\n'), rows[b-1][1]
        fresh = [(x, end) for x in new]
        if fresh:
            fresh[-1] = (fresh[-1][0], last)
        elif not last and a:
            rows[a-1] = (rows[a-1][0], '')              # the end of the file is gone, and it had no line end
        rows[a:b] = fresh
    out = ''.join(text+end for text, end in rows)
    if out == prior:
        from .auto import Rejected
        raise Rejected('The edits change nothing')
    return out


def line_ends(prior, text):
    """A complete answer keeps the line ends of the file it replaces: workers always write short ones."""
    if '\r\n' in text or prior.count('\r\n')*2 <= prior.count('\n'):
        return text
    return text.replace('\n', '\r\n')
