import uuid
from datetime import datetime


from extensions import db


route_stops = db.Table('route_stops',
    db.Column('route_id', db.Integer, db.ForeignKey('route.id'), primary_key=True),
    db.Column('rest_stop_id', db.Integer, db.ForeignKey('rest_stop.id'), primary_key=True)
)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(20))
    
    # New fields for SOS & Location tracking
    fcm_token = db.Column(db.String(255), nullable=True)
    last_lat = db.Column(db.Float, nullable=True)
    last_lng = db.Column(db.Float, nullable=True)
    last_location_time = db.Column(db.DateTime, nullable=True)
    
    bookings = db.relationship('Booking', backref='user', lazy=True)


class Company(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(20))
    address = db.Column(db.String(200))
    fcm_token = db.Column(db.String(255), nullable=True)
    routes = db.relationship('Route', backref='company', lazy=True)
    buses = db.relationship('Bus', backref='company', lazy=True)


class Staff(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(20))
    role = db.Column(db.String(20), default='STATION_STAFF') # STATION_STAFF, TICKET_OFFICE, DRIVER, ASSISTANT
    status = db.Column(db.String(20), default='Active') # Active, Inactive
    fcm_token = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Optional link to personnel records
    driver_id = db.Column(db.Integer, db.ForeignKey('driver.id'), nullable=True)
    assistant_id = db.Column(db.Integer, db.ForeignKey('assistant.id'), nullable=True)

    company = db.relationship('Company', backref=db.backref('staff_members', lazy=True))


class Route(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'), nullable=False)
    start_point = db.Column(db.String(100), nullable=False)
    end_point = db.Column(db.String(100), nullable=False)
    waypoints = db.Column(db.Text, nullable=True) # JSON list of stops
    distance_km = db.Column(db.Float, nullable=True)
    duration_hours = db.Column(db.Float, nullable=True)
    base_price = db.Column(db.Float, nullable=False)
    routing_mode = db.Column(db.String(30), default='standard') # 'standard', 'map_stops', 'route_map'
    trips = db.relationship('Trip', backref='route', lazy=True)
    stops = db.relationship('RestStop', secondary='route_stops', backref='routes', lazy='subquery')


class Bus(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'), nullable=False)
    license_plate = db.Column(db.String(20), nullable=False)
    bus_type = db.Column(db.String(50), nullable=False) # 'sleeper', 'seat', 'limousine'
    color = db.Column(db.String(30)) # New field
    total_seats = db.Column(db.Integer, nullable=False)
    seat_map = db.Column(db.Text, nullable=False) # JSON structure of seats
    driver_name = db.Column(db.String(100))
    driver_phone = db.Column(db.String(20))
    last_maintenance = db.Column(db.Date, nullable=True)
    registration_expiry = db.Column(db.Date, nullable=True)
    trips = db.relationship('Trip', backref='bus', lazy=True)


class Driver(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    license_number = db.Column(db.String(50))
    status = db.Column(db.String(20), default='Active')
    joined_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Account link
    staff_account = db.relationship('Staff', backref='driver_personnel', lazy=True, foreign_keys='Staff.driver_id')

    # Relationship to Trip
    trips = db.relationship('Trip', backref='driver_ref', lazy=True)


class Assistant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), default='Active')
    joined_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Account link
    staff_account = db.relationship('Staff', backref='assistant_personnel', lazy=True, foreign_keys='Staff.assistant_id')

    trips = db.relationship('Trip', backref='assistant_ref', lazy=True)


class Trip(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    route_id = db.Column(db.Integer, db.ForeignKey('route.id'), nullable=False)
    bus_id = db.Column(db.Integer, db.ForeignKey('bus.id'), nullable=False)
    
    # New relationships for Staff
    driver_id = db.Column(db.Integer, db.ForeignKey('driver.id'), nullable=True) 
    assistant_id = db.Column(db.Integer, db.ForeignKey('assistant.id'), nullable=True)
    
    departure_time = db.Column(db.DateTime, nullable=False)
    arrival_time = db.Column(db.DateTime, nullable=True)
    
    # Legacy/Fallback fields (can be kept for display or compatibility)
    driver_name = db.Column(db.String(100)) 
    assistant_name = db.Column(db.String(100))
    
    status = db.Column(db.String(20), default='Scheduled') # Scheduled, Running, Completed, Cancelled
    
    # New fields for operational tracking
    actual_departure = db.Column(db.DateTime, nullable=True)
    actual_arrival = db.Column(db.DateTime, nullable=True)
    delay_minutes = db.Column(db.Integer, default=0)
    cancellation_reason = db.Column(db.String(255), nullable=True)
    canceled_at = db.Column(db.DateTime, nullable=True)
    canceled_by_id = db.Column(db.Integer, db.ForeignKey('staff.id'), nullable=True) # Linked to Staff who canceled

    bookings = db.relationship('Booking', backref='trip', lazy=True)
    cargos = db.relationship('Cargo', backref='trip', lazy=True)
    transport_orders = db.relationship('TransportOrder', backref='trip', lazy=True)

    # Pricing modifiers specific to this trip (e.g., holiday surge)
    price_multiplier = db.Column(db.Float, default=1.0)

    # Real-time GPS tracking for Driver & Passengers
    current_lat = db.Column(db.Float, nullable=True)
    current_lng = db.Column(db.Float, nullable=True)
    last_location_update = db.Column(db.DateTime, nullable=True)


class Booking(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ticket_code = db.Column(db.String(10), unique=True, nullable=True) # HT12345678
    trip_id = db.Column(db.Integer, db.ForeignKey('trip.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    seat_number = db.Column(db.String(10), nullable=False)
    seat_type = db.Column(db.String(20), default='standard') # standard, vip, sleeper_lower, sleeper_upper
    passenger_name = db.Column(db.String(100), nullable=False)
    passenger_phone = db.Column(db.String(20), nullable=False)
    pickup_point = db.Column(db.String(200))
    dropoff_point = db.Column(db.String(200))
    booking_time = db.Column(db.DateTime, default=datetime.now)
    status = db.Column(db.String(20), default='HOLD') # HOLD, CONFIRMED, CANCELLED
    expires_at = db.Column(db.DateTime, nullable=True) # For holds
    ticket_price = db.Column(db.Float, nullable=False)
    payment_method = db.Column(db.String(50))
    payment_status = db.Column(db.String(20), default='Unpaid')
    payment_id = db.Column(db.String(50), nullable=True) # PayOS orderCode
    
    # New fields for boarding tracking
    boarding_status = db.Column(db.String(20), default='PENDING') # PENDING, BOARDED, DROPPED_OFF, ABSENT
    check_in_time = db.Column(db.DateTime, nullable=True)
    checked_in_by_id = db.Column(db.Integer, db.ForeignKey('staff.id'), nullable=True)
    
    # GPS and AI Vision pickup verification
    pickup_lat = db.Column(db.Float, nullable=True)
    pickup_lng = db.Column(db.Float, nullable=True)
    pickup_landmark = db.Column(db.String(200), nullable=True)
    pickup_note = db.Column(db.String(255), nullable=True)

    # Live passenger location sharing for Driver pickup
    is_sharing_location = db.Column(db.Boolean, default=False)
    live_lat = db.Column(db.Float, nullable=True)
    live_lng = db.Column(db.Float, nullable=True)
    live_location_time = db.Column(db.DateTime, nullable=True)
    
    __table_args__ = (db.UniqueConstraint('trip_id', 'seat_number', name='unique_seat_per_trip'),)


class Office(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    address = db.Column(db.String(200))
    phone = db.Column(db.String(20))
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    company = db.relationship('Company', backref=db.backref('offices', lazy=True))


class Cargo(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(db.Integer, db.ForeignKey('company.id'), nullable=False)
    trip_id = db.Column(db.Integer, db.ForeignKey('trip.id'), nullable=True)
    sender_name = db.Column(db.String(100), nullable=False)
    sender_phone = db.Column(db.String(20), nullable=False)
    receiver_name = db.Column(db.String(100), nullable=False)
    receiver_phone = db.Column(db.String(20), nullable=False)
    description = db.Column(db.Text)
    weight_kg = db.Column(db.Float)
    cost = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), default='Received')
    
    # New fields for professional cargo management
    uuid = db.Column(db.String(36), default=lambda: str(uuid.uuid4()), unique=True)
    tracking_number = db.Column(db.String(20), unique=True, nullable=False)
    cargo_type = db.Column(db.String(20), default='NORMAL') # SMALL, MEDIUM, LARGE, FRAGILE, HIGH_VALUE
    dimensions = db.Column(db.String(50), nullable=True) # LxWxH
    volume_m3 = db.Column(db.Float, nullable=True)
    qr_code_data = db.Column(db.Text, nullable=True)
    collected_at = db.Column(db.DateTime, nullable=True)
    
    payment_status = db.Column(db.String(20), default='UNPAID') # UNPAID, PAID
    cod_amount = db.Column(db.Float, default=0)
    
    # Office tracking
    sender_office_id = db.Column(db.Integer, db.ForeignKey('office.id'), nullable=True)
    receiver_office_id = db.Column(db.Integer, db.ForeignKey('office.id'), nullable=True)

    sender_office = db.relationship('Office', foreign_keys=[sender_office_id])
    receiver_office = db.relationship('Office', foreign_keys=[receiver_office_id])

    history = db.relationship('CargoHistory', backref='cargo', lazy=True)


class Review(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('booking.id'), nullable=False)
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class RestStop(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    location = db.Column(db.String(200))
    image_url = db.Column(db.String(200)) # Placeholder for image
    items = db.relationship('MenuItem', backref='rest_stop', lazy=True)
    reviews = db.relationship('RestStopReview', backref='rest_stop', lazy=True)


class MenuItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    rest_stop_id = db.Column(db.Integer, db.ForeignKey('rest_stop.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    price = db.Column(db.Float, nullable=False)
    description = db.Column(db.String(200))
    image_url = db.Column(db.String(200))


class FoodOrder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('booking.id'), nullable=False)
    # JSON: {"Item Name": {"qty": 2, "price": 50000}}
    order_details = db.Column(db.Text, nullable=False) 
    total_price = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), default='Ordered')


class RestStopReview(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('booking.id'), nullable=False)
    rest_stop_id = db.Column(db.Integer, db.ForeignKey('rest_stop.id'), nullable=False)
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class TransportOrder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    uuid = db.Column(db.String(36), default=lambda: str(uuid.uuid4()), unique=True)
    trip_id = db.Column(db.Integer, db.ForeignKey('trip.id'), nullable=False)
    order_code = db.Column(db.String(20), unique=True, nullable=False)
    issued_at = db.Column(db.DateTime, default=datetime.utcnow)
    issued_by_id = db.Column(db.Integer, db.ForeignKey('staff.id'), nullable=False)
    status = db.Column(db.String(20), default='ACTIVE') # ACTIVE, COMPLETED, VOID
    notes = db.Column(db.Text)

class CargoHistory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cargo_id = db.Column(db.Integer, db.ForeignKey('cargo.id'), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    location = db.Column(db.String(100))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    updated_by_id = db.Column(db.Integer, db.ForeignKey('staff.id'), nullable=True)
    remarks = db.Column(db.Text)

class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=True) # Can be User, Company, or Staff ID
    user_type = db.Column(db.String(20)) # USER, COMPANY, STAFF
    table_name = db.Column(db.String(50), nullable=False)
    record_id = db.Column(db.Integer, nullable=False)
    action = db.Column(db.String(10), nullable=False) # CREATE, UPDATE, DELETE
    old_values = db.Column(db.Text) # JSON string
    new_values = db.Column(db.Text) # JSON string
    ip_address = db.Column(db.String(45))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class TripIncident(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    trip_id = db.Column(db.Integer, db.ForeignKey('trip.id'), nullable=False)
    staff_id = db.Column(db.Integer, db.ForeignKey('staff.id'), nullable=False)
    type = db.Column(db.String(50), nullable=False) # BREAKDOWN, ACCIDENT, DELAY, OTHER
    description = db.Column(db.Text, nullable=False)
    location = db.Column(db.String(200))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(20), default='REPORTED') # REPORTED, RESOLVING, RESOLVED

class PassengerSOS(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    passenger_name = db.Column(db.String(100))
    passenger_phone = db.Column(db.String(20))
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    message = db.Column(db.Text)
    status = db.Column(db.String(20), default='PENDING') # PENDING, RESOLVED
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)
    resolved_by_id = db.Column(db.Integer, db.ForeignKey('staff.id'), nullable=True)

class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True) # null for broadcast
    type = db.Column(db.String(50), nullable=False, default='INFO') # SUCCESS, PROMO, REMINDER, SYSTEM
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'type': self.type,
            'title': self.title,
            'message': self.message,
            'is_read': self.is_read,
            'created_at': self.created_at.isoformat() + 'Z' if self.created_at else None
        }


class LocationStop(db.Model):
    __tablename__ = 'location_stops'
    id = db.Column(db.String(50), primary_key=True) # e.g. 'sg_bxmd_cu', 'dl_bx_lien_tinh'
    name = db.Column(db.String(150), nullable=False)
    area = db.Column(db.String(100), nullable=False) # e.g. 'TP. Hồ Chí Minh', 'Đà Lạt', 'Cần Thơ', 'Cư Jút'
    address = db.Column(db.String(255), nullable=True)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    location_type = db.Column(db.String(50), default='terminal') # 'terminal', 'rest_stop', 'agency'
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'area': self.area,
            'address': self.address,
            'latitude': self.latitude,
            'longitude': self.longitude,
            'location_type': self.location_type,
            'is_active': self.is_active
        }


class RouteStop(db.Model):
    __tablename__ = 'route_stops_map'
    id = db.Column(db.Integer, primary_key=True)
    route_code = db.Column(db.String(50), nullable=False) # e.g. 'sg_cj', 'sg_dl', 'sg_ct', 'hn_hp'
    stop_id = db.Column(db.String(50), db.ForeignKey('location_stops.id'), nullable=False)
    sequence = db.Column(db.Integer, nullable=False)
    stop_type = db.Column(db.String(20), default='both') # 'pickup', 'dropoff', 'both'
    direction = db.Column(db.String(20), default='forward') # 'forward', 'reverse', 'both'
    pickup_allowed = db.Column(db.Boolean, default=True)
    dropoff_allowed = db.Column(db.Boolean, default=True)

    stop = db.relationship('LocationStop', backref=db.backref('route_mappings', lazy=True))

    def to_dict(self):
        return {
            'id': self.id,
            'route_code': self.route_code,
            'stop_id': self.stop_id,
            'sequence': self.sequence,
            'stop_type': self.stop_type,
            'direction': self.direction,
            'pickup_allowed': self.pickup_allowed,
            'dropoff_allowed': self.dropoff_allowed,
            'station': self.stop.to_dict() if self.stop else None
        }


# ======================= SOS NEARBY EMERGENCY ALERT =======================
class UserLocation(db.Model):
    """Vi tri gan nhat cua nguoi dung DA DONG Y chia se (1 dong / nguoi dung).
    Chi duoc cap nhat khi app dang mo va co quyen vi tri; bi xoa khi dang xuat / het han luu tru."""
    __tablename__ = 'user_location'
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    latitude = db.Column(db.Float, nullable=True, index=True)
    longitude = db.Column(db.Float, nullable=True, index=True)
    accuracy_meters = db.Column(db.Float, nullable=True)
    updated_at = db.Column(db.DateTime, nullable=True, index=True)   # lan cuoi co toa do
    last_seen_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)  # heartbeat
    permission_status = db.Column(db.String(30), default='unknown')
    sharing_enabled = db.Column(db.Boolean, default=True)
    device_id = db.Column(db.String(64), nullable=True)


class SOSIncident(db.Model):
    __tablename__ = 'sos_incident'
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.String(36), unique=True, nullable=False, index=True)
    reporter_user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    accuracy_meters = db.Column(db.Float, nullable=True)
    location_status = db.Column(db.String(20), default='known')  # known | unknown
    address_text = db.Column(db.String(200), nullable=True)
    incident_type = db.Column(db.String(30), default='general')
    status = db.Column(db.String(20), default='active', index=True)  # active|resolved|cancelled|expired
    idempotency_key = db.Column(db.String(64), nullable=True, index=True)
    device_id = db.Column(db.String(64), nullable=True, index=True)
    flags = db.Column(db.String(200), nullable=True)  # vd: distribution_suppressed
    legacy_sos_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    last_location_update_at = db.Column(db.DateTime, nullable=True)
    resolved_at = db.Column(db.DateTime, nullable=True)
    resolved_by = db.Column(db.String(20), nullable=True)  # reporter | staff | system


class SOSNotification(db.Model):
    __tablename__ = 'sos_notification'
    __table_args__ = (db.UniqueConstraint('incident_id', 'recipient_user_id', name='uq_sos_incident_recipient'),)
    id = db.Column(db.Integer, primary_key=True)
    incident_id = db.Column(db.Integer, db.ForeignKey('sos_incident.id'), nullable=False, index=True)
    recipient_user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    distance_m = db.Column(db.Float, nullable=True)
    ring = db.Column(db.Integer, default=1)
    delivery_status = db.Column(db.String(20), default='queued')  # queued|delivered|acknowledged|responding|declined
    response = db.Column(db.String(20), nullable=True)  # helping | cannot_help
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    delivered_at = db.Column(db.DateTime, nullable=True)
    acknowledged_at = db.Column(db.DateTime, nullable=True)
    responded_at = db.Column(db.DateTime, nullable=True)
    push_sent_at = db.Column(db.DateTime, nullable=True)


class SOSAuditLog(db.Model):
    __tablename__ = 'sos_audit_log'
    id = db.Column(db.Integer, primary_key=True)
    incident_id = db.Column(db.Integer, nullable=True, index=True)
    user_id = db.Column(db.Integer, nullable=True)
    action = db.Column(db.String(40), nullable=False)
    detail = db.Column(db.String(300), nullable=True)
    ip = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class ChatMessage(db.Model):
    __tablename__ = 'chat_message'
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('booking.id'), nullable=False, index=True)
    trip_id = db.Column(db.Integer, db.ForeignKey('trip.id'), nullable=True, index=True)
    sender_role = db.Column(db.String(20), nullable=False)  # 'PASSENGER' hoặc 'OPERATOR' / 'DRIVER'
    sender_name = db.Column(db.String(100), nullable=False)
    sender_id = db.Column(db.Integer, nullable=True)
    message = db.Column(db.Text, nullable=False)
    message_type = db.Column(db.String(20), default='TEXT')  # 'TEXT', 'QUICK_REPLY', 'CALL_LOG'
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'booking_id': self.booking_id,
            'trip_id': self.trip_id,
            'sender_role': self.sender_role,
            'sender_name': self.sender_name,
            'message': self.message,
            'message_type': self.message_type,
            'is_read': self.is_read,
            'created_at': self.created_at.strftime('%H:%M %d/%m/%Y'),
            'timestamp': self.created_at.isoformat(),
        }


class CallSession(db.Model):
    __tablename__ = 'call_session'
    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('booking.id'), nullable=False, index=True)
    caller_role = db.Column(db.String(20), nullable=False)  # 'PASSENGER' hoặc 'OPERATOR'
    caller_name = db.Column(db.String(100), nullable=False)
    receiver_name = db.Column(db.String(100), nullable=False)
    caller_id = db.Column(db.Integer, nullable=True, index=True)
    receiver_id = db.Column(db.Integer, nullable=True, index=True)
    company_id = db.Column(db.Integer, nullable=True, index=True)
    trip_id = db.Column(db.Integer, nullable=True, index=True)
    status = db.Column(db.String(20), default='RINGING')  # 'RINGING', 'CONNECTING', 'CONNECTED', 'ENDED', 'MISSED', 'REJECTED', 'FAILED'
    duration_seconds = db.Column(db.Integer, default=0)
    ice_state = db.Column(db.String(30), nullable=True)
    candidate_type = db.Column(db.String(30), nullable=True)  # 'host', 'srflx', 'relay'
    failure_reason = db.Column(db.String(200), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    answered_at = db.Column(db.DateTime, nullable=True)
    connected_at = db.Column(db.DateTime, nullable=True)
    ended_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            'id': self.id,
            'call_id': self.id,
            'booking_id': self.booking_id,
            'caller_role': self.caller_role,
            'caller_name': self.caller_name,
            'receiver_name': self.receiver_name,
            'caller_id': self.caller_id,
            'receiver_id': self.receiver_id,
            'company_id': self.company_id,
            'trip_id': self.trip_id,
            'status': self.status,
            'duration_seconds': self.duration_seconds,
            'ice_state': self.ice_state,
            'candidate_type': self.candidate_type,
            'failure_reason': self.failure_reason,
            'created_at': self.created_at.strftime('%H:%M %d/%m/%Y') if self.created_at else None,
            'created_at_iso': self.created_at.isoformat() if self.created_at else None,
            'answered_at_iso': self.answered_at.isoformat() if self.answered_at else None,
            'connected_at_iso': self.connected_at.isoformat() if self.connected_at else None,
            'ended_at_iso': self.ended_at.isoformat() if self.ended_at else None,
        }


class CallSignal(db.Model):
    """Lưu trữ tín hiệu WebRTC (offer/answer/candidate) trong DB để chống race condition."""
    __tablename__ = 'call_signal'
    id = db.Column(db.Integer, primary_key=True)
    call_id = db.Column(db.Integer, db.ForeignKey('call_session.id'), nullable=False, index=True)
    booking_id = db.Column(db.Integer, db.ForeignKey('booking.id'), nullable=False, index=True)
    sender_id = db.Column(db.Integer, nullable=True)
    receiver_id = db.Column(db.Integer, nullable=True)
    sender_role = db.Column(db.String(30), nullable=False)
    client_id = db.Column(db.String(100), nullable=False, index=True)
    signal_type = db.Column(db.String(30), nullable=False)  # 'offer', 'answer', 'candidate'
    payload = db.Column(db.Text, nullable=False)  # JSON string
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    consumed_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        import json as _json
        try:
            parsed_payload = _json.loads(self.payload) if isinstance(self.payload, str) else self.payload
        except Exception:
            parsed_payload = self.payload
        return {
            'id': self.id,
            'call_id': self.call_id,
            'booking_id': self.booking_id,
            'sender_id': self.sender_id,
            'receiver_id': self.receiver_id,
            'sender_role': self.sender_role,
            'client_id': self.client_id,
            'signal_type': self.signal_type,
            'payload': parsed_payload,
            'timestamp': self.created_at.isoformat() if self.created_at else None,
            'consumed_at': self.consumed_at.isoformat() if self.consumed_at else None,
        }


def _auto_patch_sqlite_schema():
    """Tự động thêm cột vào SQLite nếu DB trên host chưa có cột mới, tránh lỗi no such column."""
    import sqlite3
    import os
    import glob
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, 'instance', 'bus_booking.db'),
        os.path.join(base_dir, 'bus_booking.db'),
        os.path.join(os.getcwd(), 'instance', 'bus_booking.db'),
        os.path.join(os.getcwd(), 'bus_booking.db'),
        '/home/nhkhouas/vexekhach.aweb.io.vn/instance/bus_booking.db',
        '/home/nhkhouas/vexekhach.aweb.io.vn/bus_booking.db',
    ]
    for pattern in [
        os.path.join(base_dir, '*.db'),
        os.path.join(base_dir, 'instance', '*.db'),
        '/home/nhkhouas/vexekhach.aweb.io.vn/*.db',
        '/home/nhkhouas/vexekhach.aweb.io.vn/instance/*.db',
    ]:
        try:
            candidates.extend(glob.glob(pattern))
        except Exception:
            pass

    seen = set()
    for db_path in candidates:
        if db_path not in seen and os.path.exists(db_path):
            seen.add(db_path)
            try:
                conn = sqlite3.connect(db_path)
                c = conn.cursor()

                c.execute("PRAGMA table_info(trip)")
                trip_cols = [r[1] for r in c.fetchall()]
                if trip_cols:
                    if 'current_lat' not in trip_cols:
                        c.execute("ALTER TABLE trip ADD COLUMN current_lat FLOAT")
                    if 'current_lng' not in trip_cols:
                        c.execute("ALTER TABLE trip ADD COLUMN current_lng FLOAT")
                    if 'last_location_update' not in trip_cols:
                        c.execute("ALTER TABLE trip ADD COLUMN last_location_update DATETIME")

                c.execute("PRAGMA table_info(booking)")
                b_cols = [r[1] for r in c.fetchall()]
                if b_cols:
                    if 'is_sharing_location' not in b_cols:
                        c.execute("ALTER TABLE booking ADD COLUMN is_sharing_location BOOLEAN DEFAULT 0")
                    if 'live_lat' not in b_cols:
                        c.execute("ALTER TABLE booking ADD COLUMN live_lat FLOAT")
                    if 'live_lng' not in b_cols:
                        c.execute("ALTER TABLE booking ADD COLUMN live_lng FLOAT")
                    if 'live_location_time' not in b_cols:
                        c.execute("ALTER TABLE booking ADD COLUMN live_location_time DATETIME")

                c.execute("""
                CREATE TABLE IF NOT EXISTS chat_message (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    booking_id INTEGER NOT NULL,
                    trip_id INTEGER,
                    sender_role VARCHAR(20) NOT NULL,
                    sender_name VARCHAR(100) NOT NULL,
                    sender_id INTEGER,
                    message TEXT NOT NULL,
                    message_type VARCHAR(20) DEFAULT 'TEXT',
                    is_read BOOLEAN DEFAULT 0,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
                """)

                c.execute("""
                CREATE TABLE IF NOT EXISTS call_session (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    booking_id INTEGER NOT NULL,
                    caller_role VARCHAR(20) NOT NULL,
                    caller_name VARCHAR(100) NOT NULL,
                    receiver_name VARCHAR(100) NOT NULL,
                    caller_id INTEGER,
                    receiver_id INTEGER,
                    company_id INTEGER,
                    trip_id INTEGER,
                    status VARCHAR(20) DEFAULT 'RINGING',
                    duration_seconds INTEGER DEFAULT 0,
                    ice_state VARCHAR(30),
                    candidate_type VARCHAR(30),
                    failure_reason VARCHAR(200),
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    answered_at DATETIME,
                    connected_at DATETIME,
                    ended_at DATETIME
                )
                """)

                c.execute("PRAGMA table_info(call_session)")
                cs_cols = [r[1] for r in c.fetchall()]
                if cs_cols:
                    for col_name, col_def in [
                        ('caller_id', 'INTEGER'),
                        ('receiver_id', 'INTEGER'),
                        ('company_id', 'INTEGER'),
                        ('trip_id', 'INTEGER'),
                        ('ice_state', 'VARCHAR(30)'),
                        ('candidate_type', 'VARCHAR(30)'),
                        ('failure_reason', 'VARCHAR(200)'),
                        ('answered_at', 'DATETIME'),
                        ('connected_at', 'DATETIME'),
                    ]:
                        if col_name not in cs_cols:
                            c.execute(f"ALTER TABLE call_session ADD COLUMN {col_name} {col_def}")

                c.execute("""
                CREATE TABLE IF NOT EXISTS call_signal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id INTEGER NOT NULL,
                    booking_id INTEGER NOT NULL,
                    sender_id INTEGER,
                    receiver_id INTEGER,
                    sender_role VARCHAR(30) NOT NULL,
                    client_id VARCHAR(100) NOT NULL,
                    signal_type VARCHAR(30) NOT NULL,
                    payload TEXT NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    consumed_at DATETIME
                )
                """)
                c.execute("CREATE INDEX IF NOT EXISTS ix_call_signal_call_id ON call_signal (call_id)")
                c.execute("CREATE INDEX IF NOT EXISTS ix_call_signal_booking_id ON call_signal (booking_id)")
                c.execute("CREATE INDEX IF NOT EXISTS ix_call_signal_created_at ON call_signal (created_at)")

                for tbl in ('company', 'staff'):
                    c.execute(f"PRAGMA table_info({tbl})")
                    t_cols = [r[1] for r in c.fetchall()]
                    if t_cols and 'fcm_token' not in t_cols:
                        c.execute(f"ALTER TABLE {tbl} ADD COLUMN fcm_token VARCHAR(255)")

                conn.commit()
                conn.close()
            except Exception:
                pass


_auto_patch_sqlite_schema()

