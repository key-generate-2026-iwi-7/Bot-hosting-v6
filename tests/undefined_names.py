"""Tiny undefined-name checker (pyflakes isn't installed, no network)."""
import ast, builtins, sys

def bound_names(node):
    names = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)): names.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): names.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names: names.add((a.asname or a.name).split('.')[0])
        elif isinstance(n, ast.ExceptHandler) and n.name: names.add(n.name)
        elif isinstance(n, ast.arg): names.add(n.arg)
        elif isinstance(n, (ast.Global, ast.Nonlocal)): names.update(n.names)
    return names

def check(path):
    tree = ast.parse(open(path, encoding='utf-8').read(), path)
    module_names = set(dir(builtins)) | {'__file__', '__name__'}
    def top(body):
        for st in body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                module_names.add(st.name)
            elif isinstance(st, (ast.Import, ast.ImportFrom)):
                for a in st.names: module_names.add((a.asname or a.name).split('.')[0])
            elif isinstance(st, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                for fld in ('body','orelse','finalbody'): top(getattr(st, fld, []) or [])
                for h in getattr(st,'handlers',[]) : top(h.body)
            else:
                for n in ast.walk(st):
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store): module_names.add(n.id)
                    if isinstance(n,(ast.Global,)): module_names.update(n.names)
    top(tree.body)
    problems = []
    def visit_func(f, outer):
        local = bound_names(f) | outer
        for n in ast.walk(f):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in local:
                problems.append((n.lineno, n.id, f.name))
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visit_func(n, module_names)
    return sorted(set(problems))

if __name__ == '__main__':
    bad = False
    for p in sys.argv[1:]:
        for ln, name, fn in check(p):
            bad = True
            print(f"{p}:{ln}: undefined name '{name}' in {fn}()")
    print("FAIL" if bad else "OK: no undefined names")
