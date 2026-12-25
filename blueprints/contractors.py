"""
Contractors blueprint — suppliers/contractors management, employees
"""
from datetime import datetime
from flask import Blueprint, request, redirect, url_for, flash, render_template
from flask_login import login_required
from flask_babel import gettext as _

from models import db, Contractor, ContractorEmployee, now_local
from utils import role_required, log_audit, safe_commit, safe_int, safe_float, safe_date

bp = Blueprint('contractors', __name__, url_prefix='/contractors')


@bp.route('/')
@login_required
@role_required('admin', 'director')
def contractors_list():
    from sqlalchemy.orm import selectinload
    contractors = (Contractor.query
                   .options(selectinload(Contractor.machines))
                   .filter_by(is_active=True).order_by(Contractor.company_name).limit(200).all())
    return render_template('contractors.html', contractors=contractors)


@bp.route('/new', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def contractor_new():
    if request.method == 'POST':
        cname = (request.form.get('company_name') or '').strip()
        if not cname:
            flash(_('Company name is required'), 'error')
            return redirect(url_for('contractors.contractor_new'))
        d_start = safe_date(request.form.get('contract_start'))
        d_end = safe_date(request.form.get('contract_end'))
        c = Contractor(
            company_name=cname,
            contact_person=request.form.get('contact_person', ''),
            contact_position=request.form.get('contact_position', ''),
            phone=request.form.get('phone', ''),
            phone2=request.form.get('phone2', ''),
            email=request.form.get('email', ''),
            website=request.form.get('website', ''),
            address=request.form.get('address', ''),
            postcode=request.form.get('postcode', ''),
            city=request.form.get('city', ''),
            country=request.form.get('country', 'Nederland'),
            kvk_number=request.form.get('kvk_number', ''),
            btw_number=request.form.get('btw_number', ''),
            iban=request.form.get('iban', ''),
            service_type=request.form.get('service_type', ''),
            contract_number=request.form.get('contract_number', ''),
            contract_start=d_start.date() if d_start else None,
            contract_end=d_end.date() if d_end else None,
            notes=request.form.get('notes', '')
        )
        db.session.add(c)
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('contractors.contractor_new'))
        log_audit('create', 'contractor', c.id, c.company_name)
        flash(_('Contractor added'), 'success')
        return redirect(url_for('contractors.contractor_detail', contractor_id=c.id))
    return render_template('contractor_form.html', contractor=None)


@bp.route('/<int:contractor_id>')
@login_required
@role_required('admin', 'director')
def contractor_detail(contractor_id):
    c = Contractor.query.get_or_404(contractor_id)
    today = now_local().date()
    return render_template('contractor_detail.html', contractor=c, today=today)


@bp.route('/<int:contractor_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def contractor_edit(contractor_id):
    c = db.get_or_404(Contractor, contractor_id)
    if request.method == 'POST':
        c.company_name = (request.form.get('company_name') or c.company_name).strip() or c.company_name
        c.contact_person = request.form.get('contact_person', '')
        c.contact_position = request.form.get('contact_position', '')
        c.phone = request.form.get('phone', '')
        c.phone2 = request.form.get('phone2', '')
        c.email = request.form.get('email', '')
        c.website = request.form.get('website', '')
        c.address = request.form.get('address', '')
        c.postcode = request.form.get('postcode', '')
        c.city = request.form.get('city', '')
        c.country = request.form.get('country', 'Nederland')
        c.kvk_number = request.form.get('kvk_number', '')
        c.btw_number = request.form.get('btw_number', '')
        c.iban = request.form.get('iban', '')
        c.service_type = request.form.get('service_type', '')
        c.contract_number = request.form.get('contract_number', '')
        d = safe_date(request.form.get('contract_start'))
        c.contract_start = d.date() if d else None
        d = safe_date(request.form.get('contract_end'))
        c.contract_end = d.date() if d else None
        c.notes = request.form.get('notes', '')
        if not safe_commit():
            flash(_('Save failed. Please try again.'), 'error')
            return redirect(url_for('contractors.contractor_edit', contractor_id=contractor_id))
        log_audit('update', 'contractor', c.id, c.company_name)
        flash(_('Contractor updated'), 'success')
        return redirect(url_for('contractors.contractor_detail', contractor_id=c.id))
    return render_template('contractor_form.html', contractor=c)


@bp.route('/<int:contractor_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def contractor_delete(contractor_id):
    c = Contractor.query.get_or_404(contractor_id)
    c.is_active = False
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('contractors.contractor_detail', contractor_id=contractor_id))
    log_audit('delete', 'contractor', c.id, c.company_name)
    flash(_('Contractor deactivated'), 'success')
    return redirect(url_for('contractors.contractors_list'))


@bp.route('/<int:contractor_id>/add-employee', methods=['POST'])
@login_required
@role_required('admin')
def contractor_add_employee(contractor_id):
    c = Contractor.query.get_or_404(contractor_id)
    emp = ContractorEmployee(
        contractor_id=c.id,
        name=request.form['name'],
        position=request.form.get('position', ''),
        phone=request.form.get('phone', ''),
        email=request.form.get('email', ''),
        notes=request.form.get('notes', '')
    )
    db.session.add(emp)
    if not safe_commit():
        flash(_('Save failed. Please try again.'), 'error')
        return redirect(url_for('contractors.contractor_detail', contractor_id=c.id))
    flash(_('Employee added'), 'success')
    return redirect(url_for('contractors.contractor_detail', contractor_id=c.id))


@bp.route('/employee/<int:emp_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def contractor_delete_employee(emp_id):
    emp = ContractorEmployee.query.get_or_404(emp_id)
    cid = emp.contractor_id
    db.session.delete(emp)
    if not safe_commit():
        flash(_('Delete failed. Please try again.'), 'error')
        return redirect(url_for('contractors.contractor_detail', contractor_id=cid))
    flash(_('Employee removed'), 'success')
    return redirect(url_for('contractors.contractor_detail', contractor_id=cid))
