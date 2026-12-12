from contextvars import ContextVar


_UNSET = object()
_active_branch = ContextVar("active_branch", default=_UNSET)


def get_active_branch():
    return _active_branch.get()


def has_active_branch_context():
    return _active_branch.get() is not _UNSET


def set_active_branch(branch):
    return _active_branch.set(branch)


def reset_active_branch(token):
    _active_branch.reset(token)


def active_branch_identity(default_name="Main Branch", default_code="MAIN"):
    branch = get_active_branch()
    if has_active_branch_context():
        if branch is None:
            return None, None
        return branch.name, branch.code
    return default_name, default_code
