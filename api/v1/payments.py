import time
import random
import os
from flask import request, current_app
from models import Booking
from extensions import db, payos_client

from . import api_v1_bp
from .errors import api_success, api_error
from .decorators import jwt_required


def _get_domain():
    return os.getenv('DOMAIN', 'http://127.0.0.1:5000')


@api_v1_bp.route('/payments/create', methods=['POST'])
@jwt_required()
def create_payment():
    user = request.current_user
    data = request.json or {}
    booking_ids = data.get('booking_ids')
    booking_id = data.get('booking_id')

    if isinstance(booking_ids, list) and len(booking_ids) > 0:
        ids = [int(i) for i in booking_ids if str(i).isdigit()]
    elif booking_id is not None and str(booking_id).isdigit():
        ids = [int(booking_id)]
    else:
        ids = []

    if not ids:
        return api_error(message='Vui long cung cap booking_id', error_code='MISSING_DATA', status=400)

    bookings = Booking.query.filter(Booking.id.in_(ids), Booking.user_id == user.id).all()
    if len(bookings) != len(set(ids)):
        return api_error(message='Khong tim thay ve', error_code='BOOKING_NOT_FOUND', status=404)

    for b in bookings:
        if b.status == 'CANCELLED':
            return api_error(message=f'Ve {b.ticket_code} da bi huy', error_code='BOOKING_CANCELLED', status=400)
        if b.payment_status == 'Paid':
            return api_error(message=f'Ve {b.ticket_code} da duoc thanh toan', error_code='ALREADY_PAID', status=400)

    first = bookings[0]
    total_amount = sum(int(b.ticket_price or 0) for b in bookings)
    desc = f'Ve {first.ticket_code}' if len(bookings) == 1 else f'{len(bookings)} ve {first.ticket_code}'

    if payos_client is None:
        return api_success(
            message='PayOS chua duoc cau hinh',
            data={
                'order_code': 999999,
                'checkout_url': None,
                'qr_code': None,
                'amount': total_amount,
                'description': desc,
                'status': 'PENDING',
                'is_mock': True,
            }
        )

    try:
        from payos.type import ItemData, PaymentData
        order_code = int(time.time()) % 100000000 + random.randint(1, 999)
        domain = _get_domain()
        route_name = first.trip.route.start_point + ' - ' + first.trip.route.end_point if first.trip else 'Ve xe khach'
        payment_data = PaymentData(
            orderCode=order_code,
            amount=total_amount,
            description=desc[:25],
            items=[ItemData(name=route_name, quantity=len(bookings), price=int(first.ticket_price or 0))],
            returnUrl=domain + '/api/v1/payments/return',
            cancelUrl=domain + '/api/v1/payments/cancel',
        )
        response = payos_client.createPaymentLink(payment_data)
        for b in bookings:
            b.payment_id = str(order_code)
            b.payment_method = 'PayOS'
        db.session.commit()
        return api_success(
            message='Tao lien ket thanh toan thanh cong',
            data={
                'order_code': order_code,
                'checkout_url': response.checkoutUrl,
                'qr_code': response.qrCode,
                'amount': total_amount,
                'description': desc,
                'status': 'PENDING',
                'is_mock': False,
            }
        )
    except Exception as e:
        current_app.logger.error('PayOS create error: ' + str(e))
        return api_error(message='Loi tao thanh toan: ' + str(e), error_code='PAYMENT_CREATE_ERROR', status=500)


@api_v1_bp.route('/payments/<int:booking_id>/status', methods=['GET'])
@jwt_required()
def get_payment_status(booking_id):
    user = request.current_user
    booking = Booking.query.filter_by(id=booking_id, user_id=user.id).first()
    if not booking:
        return api_error(message='Khong tim thay ve', error_code='BOOKING_NOT_FOUND', status=404)

    if booking.payment_status == 'Paid':
        return api_success(data={'payment_status': 'Paid', 'booking_status': booking.status, 'is_paid': True})

    if not booking.payment_id:
        return api_success(data={'payment_status': booking.payment_status, 'booking_status': booking.status, 'is_paid': False})

    if payos_client is None:
        return api_success(data={'payment_status': booking.payment_status, 'booking_status': booking.status, 'is_paid': False})

    try:
        payment_info = payos_client.getPaymentLinkInformation(int(booking.payment_id))
        if payment_info.status == 'PAID':
            grouped = Booking.query.filter_by(payment_id=booking.payment_id, user_id=user.id).all()
            for b in grouped:
                b.payment_status = 'Paid'
                b.status = 'CONFIRMED'
                b.payment_method = 'PayOS'
            db.session.commit()
            return api_success(data={'payment_status': 'Paid', 'booking_status': 'CONFIRMED', 'is_paid': True})
        return api_success(data={'payment_status': payment_info.status, 'booking_status': booking.status, 'is_paid': False})
    except Exception as e:
        return api_success(data={'payment_status': booking.payment_status, 'booking_status': booking.status, 'is_paid': False})


@api_v1_bp.route('/payments/return', methods=['GET'])
def payment_return():
    return api_success(message='Thanh toan da duoc ghi nhan.')


@api_v1_bp.route('/payments/cancel', methods=['GET'])
def payment_cancel():
    return api_error(message='Thanh toan da bi huy.', error_code='PAYMENT_CANCELLED', status=400)
