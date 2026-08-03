import csv
import os
from datetime import datetime, timezone
from functools import wraps
from io import BytesIO, StringIO

import requests
from flask import Flask, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import or_
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('APP_SECRET', 'change-me-in-production')
db_url = os.getenv('DATABASE_URL', 'sqlite:///mgrill_crm.db')
if db_url.startswith('postgres://'):
    db_url = db_url.replace('postgres://', 'postgresql://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

BUSINESS_NAME = os.getenv('BUSINESS_NAME', 'M-Grill - Solution of Balcony')
DEFAULT_ADMIN_USER = os.getenv('ADMIN_USER', 'm-grill')
DEFAULT_ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', 'ChangeMe123!')
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY', '')

# WhatsApp Cloud API settings. Store these only as Render environment variables.
WHATSAPP_TOKEN = os.getenv('WHATSAPP_TOKEN', '')
WHATSAPP_PHONE_NUMBER_ID = os.getenv('WHATSAPP_PHONE_NUMBER_ID', '')
WHATSAPP_API_VERSION = os.getenv('WHATSAPP_API_VERSION', 'v23.0')
WHATSAPP_REMINDER_TEMPLATE = os.getenv('WHATSAPP_REMINDER_TEMPLATE', 'crm_call_reminder')
WHATSAPP_TEMPLATE_LANGUAGE = os.getenv('WHATSAPP_TEMPLATE_LANGUAGE', 'en')
REMINDER_RECIPIENTS = [
    ''.join(ch for ch in n if ch.isdigit())
    for n in os.getenv('REMINDER_RECIPIENTS', '919465702447,917508523367').split(',')
    if n.strip()
]
CRON_SECRET = os.getenv('CRON_SECRET', '')


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(30), default='sales')
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Customer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(20), unique=True, nullable=False)
    location = db.Column(db.String(150), default='')
    requirement = db.Column(db.Text, default='')
    balcony_size = db.Column(db.String(80), default='')
    budget = db.Column(db.String(80), default='')
    source = db.Column(db.String(50), default='WhatsApp')
    status = db.Column(db.String(50), default='New Lead')
    next_followup = db.Column(db.DateTime, nullable=True)
    assigned_to = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Timeline(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False)
    entry_type = db.Column(db.String(30), default='note')
    content = db.Column(db.Text, nullable=False)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class FollowUp(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False)
    due_at = db.Column(db.DateTime, nullable=False)
    note = db.Column(db.Text, default='')
    reminder_type = db.Column(db.String(30), default='Call Reminder')
    reminder_before_minutes = db.Column(db.Integer, default=0)
    status = db.Column(db.String(20), default='pending')
    reminder_sent_at = db.Column(db.DateTime, nullable=True)
    reminder_status = db.Column(db.String(30), default='not_sent')
    reminder_error = db.Column(db.Text, default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def reminder_at(self):
        from datetime import timedelta
        return self.due_at - timedelta(minutes=self.reminder_before_minutes or 0)


class Quotation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=False)
    quotation_no = db.Column(db.String(40), unique=True, nullable=False)
    amount = db.Column(db.Float, default=0)
    gst_percent = db.Column(db.Float, default=18)
    details = db.Column(db.Text, default='')
    status = db.Column(db.String(30), default='Draft')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get('user_id'):
            return redirect(url_for('login'))
        return fn(*args, **kwargs)
    return wrapper


@app.context_processor
def inject_globals():
    user = db.session.get(User, session.get('user_id')) if session.get('user_id') else None
    return {'business_name': BUSINESS_NAME, 'current_user': user}


@app.route('/health')
def health():
    return {'status': 'ok'}


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = User.query.filter_by(username=username, active=True).first()
        if user and check_password_hash(user.password_hash, password):
            session['user_id'] = user.id
            return redirect(url_for('dashboard'))
        flash('Invalid username or password', 'danger')
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/')
@login_required
def dashboard():
    now = datetime.now()
    customers = Customer.query.order_by(Customer.updated_at.desc()).limit(50).all()
    due = FollowUp.query.filter(FollowUp.status == 'pending', FollowUp.due_at <= now).order_by(FollowUp.due_at.asc()).all()
    upcoming = FollowUp.query.filter(FollowUp.status == 'pending', FollowUp.due_at > now).order_by(FollowUp.due_at.asc()).limit(20).all()
    customer_map = {c.id: c for c in Customer.query.filter(Customer.id.in_({f.customer_id for f in due + upcoming})).all()} if due or upcoming else {}
    counts = {
        'customers': Customer.query.count(),
        'new': Customer.query.filter_by(status='New Lead').count(),
        'quotation': Customer.query.filter_by(status='Quotation Sent').count(),
        'due': len(due),
    }
    return render_template('dashboard.html', customers=customers, due=due, upcoming=upcoming, customer_map=customer_map, counts=counts)


@app.route('/customers/new', methods=['GET', 'POST'])
@login_required
def customer_new():
    users = User.query.filter_by(active=True).all()
    if request.method == 'POST':
        phone = ''.join(ch for ch in request.form.get('phone', '') if ch.isdigit())
        if Customer.query.filter_by(phone=phone).first():
            flash('Customer with this phone already exists', 'warning')
            return redirect(url_for('customer_new'))
        c = Customer(
            name=request.form.get('name', '').strip() or 'Unknown',
            phone=phone,
            location=request.form.get('location', ''),
            requirement=request.form.get('requirement', ''),
            balcony_size=request.form.get('balcony_size', ''),
            budget=request.form.get('budget', ''),
            source=request.form.get('source', 'WhatsApp'),
            status=request.form.get('status', 'New Lead'),
            assigned_to=request.form.get('assigned_to') or None,
        )
        db.session.add(c)
        db.session.commit()
        db.session.add(Timeline(customer_id=c.id, entry_type='lead', content='Customer profile created', created_by=session['user_id']))
        db.session.commit()
        return redirect(url_for('customer_view', customer_id=c.id))
    return render_template('customer_form.html', customer=None, users=users)


@app.route('/customers/<int:customer_id>')
@login_required
def customer_view(customer_id):
    c = Customer.query.get_or_404(customer_id)
    timeline = Timeline.query.filter_by(customer_id=c.id).order_by(Timeline.created_at.desc()).all()
    followups = FollowUp.query.filter_by(customer_id=c.id).order_by(FollowUp.due_at.desc()).all()
    quotations = Quotation.query.filter_by(customer_id=c.id).order_by(Quotation.created_at.desc()).all()
    return render_template('customer.html', c=c, timeline=timeline, followups=followups, quotations=quotations)


@app.route('/customers/<int:customer_id>/edit', methods=['GET', 'POST'])
@login_required
def customer_edit(customer_id):
    c = Customer.query.get_or_404(customer_id)
    users = User.query.filter_by(active=True).all()
    if request.method == 'POST':
        for f in ['name', 'location', 'requirement', 'balcony_size', 'budget', 'source', 'status']:
            setattr(c, f, request.form.get(f, ''))
        c.assigned_to = request.form.get('assigned_to') or None
        db.session.commit()
        db.session.add(Timeline(customer_id=c.id, entry_type='update', content='Customer details updated', created_by=session['user_id']))
        db.session.commit()
        return redirect(url_for('customer_view', customer_id=c.id))
    return render_template('customer_form.html', customer=c, users=users)


@app.route('/customers/<int:customer_id>/timeline', methods=['POST'])
@login_required
def timeline_add(customer_id):
    content = request.form.get('content', '').strip()
    entry_type = request.form.get('entry_type', 'note')
    if content:
        db.session.add(Timeline(customer_id=customer_id, entry_type=entry_type, content=content, created_by=session['user_id']))
        db.session.commit()
    return redirect(url_for('customer_view', customer_id=customer_id))


@app.route('/customers/<int:customer_id>/followup', methods=['POST'])
@login_required
def followup_add(customer_id):
    raw = request.form.get('due_at')
    try:
        due_at = datetime.fromisoformat(raw) if raw else datetime.now()
    except ValueError:
        flash('Please select a valid follow-up date and time', 'danger')
        return redirect(url_for('customer_view', customer_id=customer_id))

    f = FollowUp(
        customer_id=customer_id,
        due_at=due_at,
        note=request.form.get('note', '').strip(),
        reminder_type=request.form.get('reminder_type', 'Call Reminder'),
        reminder_before_minutes=int(request.form.get('reminder_before_minutes') or 0),
    )
    db.session.add(f)
    c = db.session.get(Customer, customer_id)
    c.next_followup = due_at
    timeline_text = (
        f'{f.reminder_type} set for {due_at.strftime("%d-%m-%Y %I:%M %p")} '
        f'(WhatsApp reminder {f.reminder_before_minutes} minute(s) before)'
    )
    db.session.add(Timeline(customer_id=customer_id, entry_type='followup', content=timeline_text, created_by=session['user_id']))
    db.session.commit()
    flash('Follow-up date, time and call reminder saved', 'success')
    return redirect(url_for('customer_view', customer_id=customer_id))


@app.route('/followups/<int:followup_id>/done')
@login_required
def followup_done(followup_id):
    f = FollowUp.query.get_or_404(followup_id)
    f.status = 'done'
    db.session.commit()
    return redirect(request.referrer or url_for('dashboard'))


@app.route('/followups/<int:followup_id>/send-reminder', methods=['POST'])
@login_required
def followup_send_now(followup_id):
    f = FollowUp.query.get_or_404(followup_id)
    result = send_followup_reminder(f)
    flash(result['message'], 'success' if result['ok'] else 'danger')
    return redirect(request.referrer or url_for('dashboard'))


@app.route('/jobs/send-reminders', methods=['POST'])
def reminder_job_endpoint():
    supplied = request.headers.get('X-Cron-Secret', '') or request.args.get('secret', '')
    if not CRON_SECRET or supplied != CRON_SECRET:
        return jsonify({'ok': False, 'error': 'Unauthorized'}), 401
    return jsonify(process_due_reminders())


@app.route('/customers/<int:customer_id>/quotation', methods=['POST'])
@login_required
def quotation_add(customer_id):
    qno = f'MG-{datetime.now().strftime("%Y%m%d%H%M%S")}'
    q = Quotation(
        customer_id=customer_id,
        quotation_no=qno,
        amount=float(request.form.get('amount') or 0),
        gst_percent=float(request.form.get('gst_percent') or 18),
        details=request.form.get('details', ''),
        status='Draft',
    )
    db.session.add(q)
    db.session.add(Timeline(customer_id=customer_id, entry_type='quotation', content=f'Quotation {qno} created', created_by=session['user_id']))
    db.session.commit()
    return redirect(url_for('customer_view', customer_id=customer_id))


@app.route('/customers/<int:customer_id>/ai-suggest', methods=['POST'])
@login_required
def ai_suggest(customer_id):
    c = Customer.query.get_or_404(customer_id)
    msg = request.form.get('message', '').strip()
    return jsonify({'suggestions': generate_suggestions(c, msg)})


def generate_suggestions(c, msg):
    lower = msg.lower()
    name = c.name if c.name and c.name != 'Unknown' else 'Sir/Madam'
    if 'price' in lower or 'rate' in lower or 'quotation' in lower:
        return [
            f'Thank you {name}. Please share balcony size, location and clear photos so we can provide an accurate quotation.',
            f'Hello {name}, we can share the best rate after checking balcony dimensions and site condition. Kindly send size and photos.',
            f'Thank you for your enquiry. Please share your location and approximate balcony size; our team will prepare the quotation.',
        ]
    if 'visit' in lower or 'site' in lower:
        return [
            f'Thank you {name}. Please share a suitable date, time and site location for the measurement visit.',
            f'We can arrange a site visit. Kindly confirm your preferred time and complete address.',
            f'Our team can visit for measurement. Please send location and a convenient appointment time.',
        ]
    return [
        f'Thank you {name} for contacting M-Grill. Please share your balcony requirement, size, location and photos.',
        f'Hello {name}, we have received your message. Kindly share the site details so our team can assist you better.',
        f'Thank you for your enquiry. Please tell us the balcony size and city/location for the next step.',
    ]


def send_whatsapp_template(to_number, body_parameters):
    if not WHATSAPP_TOKEN or not WHATSAPP_PHONE_NUMBER_ID:
        return False, 'WhatsApp Cloud API credentials are not configured on Render.'
    url = f'https://graph.facebook.com/{WHATSAPP_API_VERSION}/{WHATSAPP_PHONE_NUMBER_ID}/messages'
    payload = {
        'messaging_product': 'whatsapp',
        'to': to_number,
        'type': 'template',
        'template': {
            'name': WHATSAPP_REMINDER_TEMPLATE,
            'language': {'code': WHATSAPP_TEMPLATE_LANGUAGE},
            'components': [
                {
                    'type': 'body',
                    'parameters': [{'type': 'text', 'text': str(value)} for value in body_parameters],
                }
            ],
        },
    }
    try:
        response = requests.post(
            url,
            json=payload,
            headers={'Authorization': f'Bearer {WHATSAPP_TOKEN}', 'Content-Type': 'application/json'},
            timeout=20,
        )
        if response.ok:
            return True, 'sent'
        return False, f'Meta API {response.status_code}: {response.text[:500]}'
    except requests.RequestException as exc:
        return False, f'Network error: {exc}'


def send_followup_reminder(followup):
    customer = db.session.get(Customer, followup.customer_id)
    if not customer:
        return {'ok': False, 'message': 'Customer not found'}
    if not REMINDER_RECIPIENTS:
        return {'ok': False, 'message': 'No reminder recipients configured'}

    params = [
        followup.reminder_type or 'Call Reminder',
        customer.name,
        customer.phone,
        followup.due_at.strftime('%d-%m-%Y'),
        followup.due_at.strftime('%I:%M %p'),
        followup.note or 'Please contact the customer and update CRM.',
    ]
    errors = []
    sent_count = 0
    for number in REMINDER_RECIPIENTS:
        ok, detail = send_whatsapp_template(number, params)
        if ok:
            sent_count += 1
        else:
            errors.append(f'{number}: {detail}')

    if sent_count == len(REMINDER_RECIPIENTS):
        followup.reminder_sent_at = datetime.utcnow()
        followup.reminder_status = 'sent'
        followup.reminder_error = ''
        db.session.add(Timeline(
            customer_id=customer.id,
            entry_type='reminder',
            content=f'WhatsApp {followup.reminder_type} sent to {", ".join(REMINDER_RECIPIENTS)}',
            created_by=None,
        ))
        db.session.commit()
        return {'ok': True, 'message': 'WhatsApp call reminder sent to both configured numbers'}

    followup.reminder_status = 'failed' if sent_count == 0 else 'partial'
    followup.reminder_error = ' | '.join(errors)
    db.session.commit()
    return {
        'ok': False,
        'message': f'Reminder sent to {sent_count}/{len(REMINDER_RECIPIENTS)} numbers. ' + (' | '.join(errors) if errors else ''),
    }


def process_due_reminders():
    now = datetime.now()
    candidates = FollowUp.query.filter(
        FollowUp.status == 'pending',
        FollowUp.reminder_sent_at.is_(None),
    ).order_by(FollowUp.due_at.asc()).all()
    due_items = [f for f in candidates if f.reminder_at <= now]
    results = []
    for followup in due_items:
        result = send_followup_reminder(followup)
        results.append({'followup_id': followup.id, **result})
    return {'ok': True, 'processed': len(results), 'results': results}


@app.route('/export/customers.csv')
@login_required
def export_customers():
    out = StringIO()
    writer = csv.writer(out)
    writer.writerow(['Name', 'Phone', 'Location', 'Requirement', 'Size', 'Budget', 'Source', 'Status', 'Next Follow-up'])
    for c in Customer.query.order_by(Customer.created_at.desc()).all():
        writer.writerow([c.name, c.phone, c.location, c.requirement, c.balcony_size, c.budget, c.source, c.status, c.next_followup or ''])
    data = BytesIO(out.getvalue().encode('utf-8-sig'))
    return send_file(data, mimetype='text/csv', as_attachment=True, download_name='mgrill_customers.csv')


@app.route('/users', methods=['GET', 'POST'])
@login_required
def users():
    current = db.session.get(User, session['user_id'])
    if current.role != 'admin':
        flash('Admin access required', 'danger')
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        if User.query.count() >= 4:
            flash('V1 supports maximum 4 users', 'warning')
        else:
            u = User(
                username=request.form['username'].strip(),
                password_hash=generate_password_hash(request.form['password']),
                role=request.form.get('role', 'sales'),
            )
            db.session.add(u)
            db.session.commit()
            flash('User created', 'success')
    return render_template('users.html', users=User.query.order_by(User.id).all())


def bootstrap():
    db.create_all()
    if not User.query.filter_by(username=DEFAULT_ADMIN_USER).first():
        db.session.add(User(username=DEFAULT_ADMIN_USER, password_hash=generate_password_hash(DEFAULT_ADMIN_PASSWORD), role='admin'))
        db.session.commit()


with app.app_context():
    bootstrap()


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', '5000')), debug=False)
