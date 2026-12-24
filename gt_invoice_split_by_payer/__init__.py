from . import services, models
from . import wizard

def uninstall_hook(env):
    """Keep protected billing records and their audit trail together."""
    from odoo.exceptions import UserError

    if env['gt.invoice.split'].sudo().search_count([], limit=1):
        raise UserError(env._(
            "Invoice split records still exist. Uninstalling would erase their history "
            "and remove billing protections. Keep the module installed."
        ))
