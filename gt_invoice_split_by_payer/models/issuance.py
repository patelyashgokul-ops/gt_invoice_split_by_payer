from odoo import _, api, models
from odoo.exceptions import ValidationError


class Move(models.Model):
    _inherit = 'account.move'

    def _gt_require_posted(self):
        protected = self.filtered(lambda m: m.gt_role in ('payer', 'reversed'))
        if protected and any(m.state != 'posted' for m in protected):
            raise ValidationError(_("Post the payer invoice before sharing, printing or applying payments."))

    def _portal_ensure_token(self):
        self._gt_require_posted()
        return super()._portal_ensure_token()

    def _get_invoice_legal_documents(self, filetype, allow_fallback=False):
        self._gt_require_posted()
        return super()._get_invoice_legal_documents(filetype, allow_fallback=allow_fallback)

    def _get_invoice_legal_documents_all(self, allow_fallback=False):
        self._gt_require_posted()
        return super()._get_invoice_legal_documents_all(allow_fallback=allow_fallback)

    def _get_move_zip_export_docs(self):
        self._gt_require_posted()
        return super()._get_move_zip_export_docs()

    def action_print_pdf(self):
        self._gt_require_posted()
        return super().action_print_pdf()

    def action_move_download_all(self):
        self._gt_require_posted()
        return super().action_move_download_all()

    def action_invoice_sent(self):
        self._gt_require_posted()
        return super().action_invoice_sent()

    def action_invoice_download_pdf(self, target='download'):
        self._gt_require_posted()
        return super().action_invoice_download_pdf(target=target)

    def action_register_payment(self):
        self._gt_require_posted()
        return super().action_register_payment()

    def _notify_thread(self, message, **kwargs):
        if not message.subtype_id.internal or message.partner_ids:
            self._gt_require_posted()
        return super()._notify_thread(message, **kwargs)


class Report(models.Model):
    _inherit = 'ir.actions.report'

    def _gt_report(self, report, ids):
        if ids and self._get_report(report).model == 'account.move':
            self.env['account.move'].browse(ids)._gt_require_posted()

    def _render_qweb_html(self, report_ref, docids, data=None):
        self._gt_report(report_ref, docids)
        return super()._render_qweb_html(report_ref, docids, data=data)

    def _pre_render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        self._gt_report(report_ref, res_ids)
        return super()._pre_render_qweb_pdf(report_ref, res_ids=res_ids, data=data)

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        self._gt_report(report_ref, res_ids)
        return super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)

    def _render_qweb_text(self, report_ref, docids, data=None):
        self._gt_report(report_ref, docids)
        return super()._render_qweb_text(report_ref, docids, data=data)


class Mail(models.Model):
    _inherit = 'mail.mail'

    def _gt_check_delivery(self):
        ids = [m.res_id for m in self if m.model == 'account.move' and m.res_id]
        if ids:
            self.env['account.move'].sudo().browse(ids).exists()._gt_require_posted()

    @api.model_create_multi
    def create(self, vals_list):
        mails = super().create(vals_list)
        mails._gt_check_delivery()
        return mails

    def _send(self, *args, **kwargs):
        self._gt_check_delivery()
        return super()._send(*args, **kwargs)


class Partial(models.Model):
    _inherit = 'account.partial.reconcile'

    @api.constrains('debit_move_id', 'credit_move_id')
    def _gt_no_draft(self):
        (self.debit_move_id | self.credit_move_id).move_id._gt_require_posted()


class Payment(models.Model):
    _inherit = 'account.payment'

    @api.constrains('invoice_ids')
    def _gt_no_draft(self):
        self.invoice_ids._gt_require_posted()

