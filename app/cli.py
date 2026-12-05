"""ابزار خط فرمان: init-db، create-superadmin و seed-demo."""
import argparse
import json
import sys

from app import create_app
from app.models import (db, Event, Form, User, ROLE_SUPER_ADMIN)


def cmd_init_db():
    app = create_app()
    with app.app_context():
        db.create_all()
    print('✔ دیتابیس آماده شد.')


def cmd_create_superadmin(username, name, password):
    app = create_app()
    with app.app_context():
        if User.query.filter_by(username=username.lower()).first() is not None:
            print('✘ این نام کاربری قبلاً وجود دارد.')
            sys.exit(1)
        user = User(username=username.lower(), name=name,
                    role=ROLE_SUPER_ADMIN, is_active=True)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    print(f'✔ مدیر ارشد «{username}» ساخته شد.')


SAMPLE_FIELDS = [
    {'key': 'f_firstname', 'label': 'نام', 'type': 'text', 'required': True,
     'active': True, 'help': '', 'maxlength': 60, 'options': []},
    {'key': 'f_lastname', 'label': 'نام خانوادگی', 'type': 'text', 'required': True,
     'active': True, 'help': '', 'maxlength': 60, 'options': []},
    {'key': 'f_sid', 'label': 'شماره دانشجویی', 'type': 'number', 'required': True,
     'active': True, 'help': '', 'maxlength': 20, 'options': []},
    {'key': 'f_mobile', 'label': 'شماره موبایل', 'type': 'phone', 'required': True,
     'active': True, 'help': '', 'maxlength': 11, 'options': []},
    {'key': 'f_major', 'label': 'رشته تحصیلی', 'type': 'select', 'required': True,
     'active': True, 'help': '', 'maxlength': 100,
     'options': ['مهندسی کامپیوتر', 'مهندسی برق', 'مهندسی مکانیک', 'پزشکی', 'سایر']},
    {'key': 'f_degree', 'label': 'مقطع تحصیلی', 'type': 'radio', 'required': True,
     'active': True, 'help': '', 'maxlength': 100,
     'options': ['کارشناسی', 'کارشناسی ارشد', 'دکتری']},
    {'key': 'f_ref', 'label': 'شماره سند پرداخت', 'type': 'payment_ref', 'required': True,
     'active': True, 'help': 'شماره پیگیری واریز وجه مراسم', 'maxlength': 100, 'options': []},
    {'key': 'f_note', 'label': 'توضیحات تکمیلی', 'type': 'textarea', 'required': False,
     'active': True, 'help': '', 'maxlength': 500, 'options': []},
]


def cmd_seed_demo():
    app = create_app()
    with app.app_context():
        ev = Event(
            title='همایش معرفی نرم‌افزارهای مهندسی',
            description='همایش یک‌روزه معرفی ابزارهای مدرن مهندسی با حضور اساتید دانشگاه. '
                        'پس از تأیید پرداخت، بلیت QR اختصاصی شما صادر می‌شود.',
            location='سالن آمفی‌تئاتر دانشکده فنی',
            capacity=200,
            is_active=True,
        )
        db.session.add(ev)
        db.session.flush()
        form = Form(
            event_id=ev.id, version=1,
            title='فرم ثبت‌نام همایش معرفی نرم‌افزارهای مهندسی',
            description='لطفاً اطلاعات زیر را با دقت تکمیل کنید. شماره سند پرداخت باید صحیح باشد.',
            success_message='ثبت‌نام شما انجام شد؛ پس از تأیید پرداخت، بلیت QR شما در همین سامانه فعال می‌شود.',
            fields_json=json.dumps(SAMPLE_FIELDS, ensure_ascii=False),
            is_active=True,
        )
        db.session.add(form)
        db.session.commit()
        print(f'✔ مراسم نمونه ساخته شد (شناسه {ev.id}) — فرم ثبت‌نام نمونه هم فعال است.')
        print('  اکنون می‌توانید با ورود مدیر، پرداخت‌ها را بررسی و بلیت صادر کنید.')


def main():
    parser = argparse.ArgumentParser(description='ابزار مدیریتی SigninUni')
    sub = parser.add_subparsers(dest='command', required=True)

    sub.add_parser('init-db', help='ساخت جداول دیتابیس')

    p_admin = sub.add_parser('create-superadmin', help='ساخت مدیر ارشد')
    p_admin.add_argument('username')
    p_admin.add_argument('name')
    p_admin.add_argument('password')

    sub.add_parser('seed-demo', help='ساخت مراسم و فرم نمونه')

    args = parser.parse_args()
    if args.command == 'init-db':
        cmd_init_db()
    elif args.command == 'create-superadmin':
        cmd_create_superadmin(args.username, args.name, args.password)
    elif args.command == 'seed-demo':
        cmd_seed_demo()


if __name__ == '__main__':
    main()
