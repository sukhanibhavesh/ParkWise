from flask import render_template, flash, redirect, url_for, request, jsonify, abort
from flask_login import current_user, login_required
from app import db
from app.main import bp
from app.models import ParkingSpot, ParkingSession, User, Notification
from datetime import datetime, timedelta, timezone

GRACE_MINUTES = 30      # time after the planned end before a spot is auto-released
REMIND_MINUTES = 15     # start warning this long before the planned end

MALLS = [
    {'slug': 'phoenix-marketcity', 'name': 'Phoenix Marketcity', 'address': 'Phoenix Marketcity, 207, Pune Nagar Road, Clover Park, Viman Nagar, Pune, Maharashtra 411014', 'map_query': 'Phoenix Marketcity Pune', 'levels': ['G', 'B1', 'B2']},
    {'slug': 'amanora-mall', 'name': 'Amanora Mall', 'address': 'Hadapsar-Kharadi Bypass, Hadapsar, Pune, Maharashtra 411028', 'map_query': 'Amanora Mall Pune', 'levels': ['G', 'B1']},
    {'slug': 'phoenix-mall-of-the-millennium', 'name': 'Phoenix Mall of the Millennium', 'address': 'Phoenix Mall of the Millennium, Wakad, Pune, Maharashtra 411057', 'map_query': 'Phoenix Mall of the Millennium Pune', 'levels': ['B1', 'B2', 'B3']},
    {'slug': 'the-pavillion', 'name': 'The Pavillion', 'address': 'Senapati Bapat Road, next to JW Marriott, Model Colony, Shivajinagar, Pune, Maharashtra 411016', 'map_query': 'The Pavillion Pune', 'levels': ['B1', 'B2']},
    {'slug': 'westend-mall', 'name': 'Westend Mall', 'address': 'DP Road, Aundh, Pune, Maharashtra 411007', 'map_query': 'Westend Mall Pune', 'levels': ['G', 'B1']},
    {'slug': 'seasons-mall', 'name': 'Seasons Mall', 'address': 'Magarpatta City, Hadapsar, Pune, Maharashtra 411013', 'map_query': 'Seasons Mall Pune', 'levels': ['B1', 'B2']},
]

FOUR_WHEELER_SPOTS_PER_LEVEL = 20
TWO_WHEELER_SPOTS_PER_LEVEL = 30
AVAILABILITY_BY_MALL = {
    'amanora-mall': {'occupied_percent': 40, 'booked_percent': 20},
}

def _naive_utc(dt):
    """Store all times as naive UTC."""
    if dt.tzinfo:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt

def _vehicle_matches(user, spot):
    """Cars (4W) only in car spots, bikes (2W) only in bike spots. No vehicle type set = Car."""
    is_bike = (user.vehicle_type or 'Car').strip().lower() in ('bike', '2w', 'two wheeler', 'two-wheeler')
    return spot.spot_type == ('2W' if is_bike else '4W')

def _type_error(user, spot):
    spot_kind = 'bike' if spot.spot_type == '2W' else 'car'
    veh_kind = 'bike' if spot_kind == 'car' else 'car'
    return f'{spot.spot_number} is a {spot_kind} spot, but {user.username}\'s vehicle is a {veh_kind}.'

def release_overdue_sessions():
    """Free spots whose planned end time passed more than GRACE_MINUTES ago (user forgot to unpark)."""
    cutoff = datetime.utcnow() - timedelta(minutes=GRACE_MINUTES)
    overdue = ParkingSession.query.filter(ParkingSession.end_time == None,
                                          ParkingSession.planned_end_time != None,
                                          ParkingSession.planned_end_time < cutoff).all()
    if not overdue:
        return
    admins = User.query.filter_by(role='admin').all()
    for s in overdue:
        s.end_time = datetime.utcnow()
        s.status = 'completed'
        spot = s.spot
        if spot and spot.occupied_by_user_id == s.user_id:
            spot.status = 'free'
            spot.occupied_by_user_id = None
        who = s.driver.username if s.driver else 'user'
        label = spot.spot_number if spot else 'spot'
        for recipient in admins + ([s.driver] if s.driver else []):
            db.session.add(Notification(recipient_id=recipient.id,
                message=f'Spot {label} was auto-released: {who} did not unpark {GRACE_MINUTES} min after the planned end time.'))
    db.session.commit()

@bp.app_context_processor
def inject_parking_alert():
    """Reminder banner shown on every page while a planned parking time is ending or over."""
    if not current_user.is_authenticated:
        return {}
    try:
        release_overdue_sessions()
        s = ParkingSession.query.filter(ParkingSession.user_id == current_user.id,
                                        ParkingSession.end_time == None,
                                        ParkingSession.planned_end_time != None).first()
        if s and datetime.utcnow() >= s.planned_end_time - timedelta(minutes=REMIND_MINUTES):
            return {'parking_alert': {
                'spot': s.spot.spot_number,
                'overdue': datetime.utcnow() >= s.planned_end_time,
                'end_iso': s.planned_end_time.isoformat() + 'Z',
                'release_iso': (s.planned_end_time + timedelta(minutes=GRACE_MINUTES)).isoformat() + 'Z'}}
    except Exception:
        db.session.rollback()
    return {}

def auto_free_expired_blocks():
    """Automatically free spots whose blocking time has expired."""
    release_overdue_sessions()
    expired_spots = ParkingSpot.query.filter(
        ParkingSpot.status == 'blocked',
        ParkingSpot.blocked_until != None,
        ParkingSpot.blocked_until < datetime.utcnow()
    ).all()
    
    if expired_spots:
        for spot in expired_spots:
            spot.status = 'free'
            spot.blocked_at = None
            spot.blocked_until = None
        db.session.commit()

@bp.route('/health')
def health():
    return jsonify({'status': 'ok', 'message': 'ParkWise is healthy'})

@bp.route('/')
@bp.route('/index')
def index():
    malls = [
        {**mall, 'availability': AVAILABILITY_BY_MALL.get(mall['slug'])}
        for mall in MALLS
    ]
    return render_template('index.html', title='Find a mall', malls=malls)

@bp.route('/malls/<slug>')
def mall_dashboard(slug):
    mall = next((item for item in MALLS if item['slug'] == slug), None)
    if mall is None:
        abort(404)

    levels, availability_summary = _mall_parking_data(mall)
    return render_template(
        'mall_dashboard.html',
        title=f"{mall['name']} parking",
        mall=mall,
        levels=levels,
        availability_summary=availability_summary,
        four_wheeler_capacity=FOUR_WHEELER_SPOTS_PER_LEVEL,
        two_wheeler_capacity=TWO_WHEELER_SPOTS_PER_LEVEL,
    )

def _mall_parking_data(mall):
    availability = AVAILABILITY_BY_MALL.get(mall['slug'])
    levels = []
    for level in mall['levels']:
        four_wheeler_codes = [f'{level}-{section}{number:02d}' for section in ('A', 'B') for number in range(1, 11)]
        two_wheeler_codes = [f'{level}-{section}{number:02d}' for section in ('C', 'D') for number in range(1, 16)]

        def prepare_spots(codes):
            if not availability:
                return [{'name': code, 'status': 'planned'} for code in codes]
            occupied_count = len(codes) * availability['occupied_percent'] // 100
            booked_count = len(codes) * availability['booked_percent'] // 100
            return [
                {
                    'name': code,
                    'status': 'occupied' if index < occupied_count else
                              'booked' if index < occupied_count + booked_count else 'available',
                }
                for index, code in enumerate(codes)
            ]

        levels.append({
            'name': level,
            'four_wheeler_spots': prepare_spots(four_wheeler_codes),
            'two_wheeler_spots': prepare_spots(two_wheeler_codes),
        })

    availability_summary = None
    if availability:
        total_spots = len(levels) * (FOUR_WHEELER_SPOTS_PER_LEVEL + TWO_WHEELER_SPOTS_PER_LEVEL)
        occupied_count = total_spots * availability['occupied_percent'] // 100
        booked_count = total_spots * availability['booked_percent'] // 100
        availability_summary = [
            {'name': 'Occupied', 'percent': availability['occupied_percent'], 'count': occupied_count, 'status': 'occupied'},
            {'name': 'Booked', 'percent': availability['booked_percent'], 'count': booked_count, 'status': 'booked'},
            {'name': 'Available', 'percent': 100 - availability['occupied_percent'] - availability['booked_percent'], 'count': total_spots - occupied_count - booked_count, 'status': 'available'},
        ]
    return levels, availability_summary

@bp.route('/malls/<slug>/park-map')
def mall_park_map(slug):
    mall = next((item for item in MALLS if item['slug'] == slug), None)
    if mall is None:
        abort(404)

    levels, availability_summary = _mall_parking_data(mall)
    map_spots = []
    next_id = 1
    for level in levels:
        for spot_type, key in (('4W', 'four_wheeler_spots'), ('2W', 'two_wheeler_spots')):
            for spot in level[key]:
                section = spot['name'].split('-')[1][0]
                map_spots.append({
                    'id': next_id,
                    'number': spot['name'],
                    'level': level['name'],
                    'section': section,
                    'type': spot_type,
                    'status': spot['status'],
                })
                next_id += 1

    return render_template(
        'mall_park_map.html',
        title=f"{mall['name']} park map",
        mall=mall,
        levels=mall['levels'],
        spots=map_spots,
        availability_summary=availability_summary,
    )
def count_free(spots, spot_type):
    return len([s for s in spots if s.status == 'free' and s.spot_type == spot_type])

def count_status(spots, status):
    return len([s for s in spots if s.status == status])

@bp.route('/my-parking')
@login_required
def my_parking():
    parked_spot = ParkingSpot.query.filter_by(occupied_by_user_id=current_user.id).first()
    active_session = None
    if parked_spot:
        active_session = ParkingSession.query.filter_by(user_id=current_user.id, spot_id=parked_spot.id, end_time=None).first()
        
    return render_template('my_parking.html', title='My Parking', 
                           parked_spot=parked_spot, 
                           active_session=active_session)

def _map_spots():
    auto_free_expired_blocks()
    return [{'id': s.id, 'number': s.spot_number, 'floor': s.floor, 'type': s.spot_type,
             'status': s.status, 'mine': s.occupied_by_user_id == current_user.id}
            for s in ParkingSpot.query.all()]

@bp.route('/park-map')
@login_required
def park_map():
    vehicle_type = 'Bike' if (current_user.vehicle_type or 'Car').strip().lower() in ('bike', '2w', 'two wheeler', 'two-wheeler') else 'Car'
    return render_template('park_map.html', title='Park Map', spots=_map_spots(),
                           vehicle=vehicle_type)

@bp.route('/park-map/data')
@login_required
def park_map_data():
    return jsonify(_map_spots())

@bp.route('/park/<int:spot_id>')
@login_required
def park(spot_id):
    spot = ParkingSpot.query.get_or_404(spot_id)
    
    if spot.status != 'free':
        flash(f'Spot is not available ({spot.status}).', 'warning')
        return redirect(url_for('main.index'))
        
    active_session = ParkingSession.query.filter_by(user_id=current_user.id, end_time=None).first()
    if active_session:
        flash('You already have a vehicle parked.', 'warning')
        return redirect(url_for('main.index'))

    if not _vehicle_matches(current_user, spot):
        flash(_type_error(current_user, spot), 'warning')
        return redirect(url_for('main.park_map'))

    hours = request.args.get('hours', type=float)
    planned_end = datetime.utcnow() + timedelta(hours=hours) if hours and 0 < hours <= 24 else None

    spot.status = 'occupied'
    spot.occupied_by_user_id = current_user.id
    
    session = ParkingSession(user_id=current_user.id, spot_id=spot.id, planned_end_time=planned_end)
    db.session.add(session)
    
    # Notify Admins
    admins = User.query.filter_by(role='admin').all()
    for admin in admins:
        notif = Notification(
            recipient_id=admin.id,
            message=f'User {current_user.username} has occupied spot {spot.spot_number}.'
        )
        db.session.add(notif)
        
    db.session.commit()
    flash(f'Parked successfully at {spot.spot_number}', 'success')
    return redirect(url_for('main.index'))

@bp.route('/extend', methods=['POST'])
@login_required
def extend_session():
    s = ParkingSession.query.filter_by(user_id=current_user.id, end_time=None).first()
    hours = request.form.get('hours', type=float) or 1
    if not s:
        flash('You have no active parking session.', 'warning')
    elif not 0 < hours <= 12:
        flash('Choose between 1 and 12 hours.', 'warning')
    else:
        base = max(s.planned_end_time or datetime.utcnow(), datetime.utcnow())
        s.planned_end_time = base + timedelta(hours=hours)
        db.session.commit()
        flash(f'Parking extended by {hours:g} hour(s).', 'success')
    return redirect(request.referrer or url_for('main.my_parking'))

@bp.route('/unpark')
@login_required
def unpark():
    active_session = ParkingSession.query.filter_by(user_id=current_user.id, end_time=None).first()
    if not active_session:
        flash('No active parking session found.', 'info')
        return redirect(url_for('main.index'))
        
    spot = active_session.spot
    spot.status = 'free'
    spot.occupied_by_user_id = None
    active_session.end_time = datetime.utcnow()
    active_session.status = 'completed'
    
    # Notify Admins
    admins = User.query.filter_by(role='admin').all()
    for admin in admins:
        notif = Notification(
            recipient_id=admin.id,
            message=f'User {current_user.username} has vacated spot {spot.spot_number}.'
        )
        db.session.add(notif)
        
    db.session.commit()
    flash('Unparked successfully.', 'success')
    return redirect(url_for('main.index'))

@bp.route('/notifications')
@login_required
def get_notifications():
    notifications = Notification.query.filter_by(recipient_id=current_user.id).order_by(Notification.timestamp.desc()).limit(10).all()
    return jsonify([{
        'id': n.id,
        'message': n.message,
        'timestamp': n.timestamp.strftime('%H:%M:%S'),
        'is_read': n.is_read
    } for n in notifications])

@bp.route('/notifications/read', methods=['POST'])
@login_required
def mark_read():
    Notification.query.filter_by(recipient_id=current_user.id, is_read=False).update({Notification.is_read: True})
    db.session.commit()
    return jsonify({'status': 'success'})

@bp.route('/profile')
@login_required
def profile():
    return render_template('profile.html', title='My Profile')

@bp.route('/profile/update', methods=['POST'])
@login_required
def update_profile():
    data = request.form
    
    new_username = data.get('username')
    new_password = data.get('password')
    
    # Username uniqueness check if changed
    if new_username and new_username != current_user.username:
        user_exists = User.query.filter_by(username=new_username).first()
        if user_exists:
            flash('Username is already taken. Please choose another.', 'danger')
            return redirect(url_for('main.profile'))
        current_user.username = new_username

    # Password update check
    if new_password and len(new_password.strip()) > 0:
        current_user.set_password(new_password)
    
    current_user.first_name = data.get('first_name', current_user.first_name)
    current_user.last_name = data.get('last_name', current_user.last_name)
    current_user.email = data.get('email', current_user.email)
    current_user.phone_number = data.get('phone_number', current_user.phone_number)
    current_user.address = data.get('address', current_user.address)
    current_user.vehicle_type = data.get('vehicle_type', current_user.vehicle_type)
    current_user.license_plate = data.get('license_plate', current_user.license_plate)
    current_user.status = data.get('status', current_user.status)
    
    db.session.commit()
    flash('Profile credentials and details updated successfully!', 'success')
    return redirect(url_for('main.profile'))

@bp.route('/admin')
@login_required
def admin():
    if current_user.role != 'admin':
        flash('Access denied.', 'danger')
        return redirect(url_for('main.index'))
        
    spots = ParkingSpot.query.all()
    
    # Calculate Metrics
    car_spots = [s for s in spots if s.spot_type == '4W']
    bike_spots = [s for s in spots if s.spot_type == '2W']
    
    total_cars = len(car_spots)
    avail_cars = len([s for s in car_spots if s.status == 'free'])
    
    total_bikes = len(bike_spots)
    avail_bikes = len([s for s in bike_spots if s.status == 'free'])
    
    occupied_count = len([s for s in spots if s.status == 'occupied'])
    blocked_count = len([s for s in spots if s.status == 'blocked'])
    booked_count = len([s for s in spots if s.status == 'booked'])

    users = User.query.all()

    return render_template('admin.html', title='Admin Management',
                           spots=spots, users=users,
                           total_cars=total_cars, avail_cars=avail_cars,
                           total_bikes=total_bikes, avail_bikes=avail_bikes,
                           occupied_count=occupied_count, blocked_count=blocked_count,
                           booked_count=booked_count)

@bp.route('/admin/override', methods=['POST'])
@login_required
def admin_override():
    if current_user.role != 'admin':
        return redirect(url_for('main.index'))
        
    spot_num = request.form.get('spot_number')
    action = request.form.get('action')
    
    spot = ParkingSpot.query.filter_by(spot_number=spot_num).first()
    if not spot:
        flash(f'Spot {spot_num} not found.', 'danger')
        return redirect(url_for('main.admin'))
        
    if action == 'block':
        if spot.status == 'occupied':
            flash(f'Cannot block {spot_num} because it is occupied.', 'warning')
        else:
            spot.status = 'blocked'
            db.session.commit()
            flash(f'Spot {spot_num} is now BLOCKED.', 'success')
            
    elif action == 'free':
        if spot.status == 'occupied':
             flash(f'Cannot free {spot_num} because it is occupied by a user.', 'warning')
        else:
            spot.status = 'free'
            db.session.commit()
            flash(f'Spot {spot_num} is now AVAILABLE.', 'success')
            
    return redirect(url_for('main.admin'))

@bp.route('/admin/bulk_update', methods=['POST'])
@login_required
def admin_bulk_update():
    if current_user.role != 'admin':
        return redirect(url_for('main.index'))
        
    spot_nums = request.form.get('spot_numbers').split(',')
    action = request.form.get('action')
    
    count = 0
    for num in spot_nums:
        spot_num = num.strip()
        spot = ParkingSpot.query.filter_by(spot_number=spot_num).first()
        if spot:
            if action == 'block' and spot.status != 'occupied':
                spot.status = 'blocked'
                count += 1
            elif action == 'free':
                # If occupied by user, we should probably clear session too? 
                # For safety, let's only free non-occupied for now, or clear session if forcing free.
                # Simplest: Only free if blocked or free.
                if spot.status == 'blocked':
                    spot.status = 'free'
                    count += 1
    
    db.session.commit()
    flash(f'Bulk Updated {count} spots to {action}.', 'success')
    return redirect(url_for('main.admin'))

@bp.route('/admin/bulk_update_id', methods=['POST'])
@login_required
def admin_bulk_update_id():
    if current_user.role != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
        
    data = request.get_json()
    spot_ids = data.get('spot_ids', [])
    action = data.get('action')
    
    if not spot_ids or action not in ['free', 'blocked']:
        return jsonify({'success': False, 'error': 'Invalid request'}), 400
        
    count = 0
    for sid in spot_ids:
        spot = ParkingSpot.query.get(sid)
        if spot:
            if action == 'blocked' and spot.status != 'occupied':
                spot.status = 'blocked'
                count += 1
            elif action == 'free' and spot.status != 'occupied':
                spot.status = 'free'
                count += 1
    
    db.session.commit()
    
    # Calculate fresh stats
    spots = ParkingSpot.query.all()
    stats = {
        'free_cars': len([s for s in spots if s.spot_type == '4W' and s.status == 'free']),
        'free_bikes': len([s for s in spots if s.spot_type == '2W' and s.status == 'free']),
        'occupied': len([s for s in spots if s.status == 'occupied']),
        'blocked': len([s for s in spots if s.status == 'blocked'])
    }
    
    return jsonify({'success': True, 'count': count, 'stats': stats})

@bp.route('/admin/assign_spot', methods=['POST'])
@login_required
def admin_assign_spot():
    if current_user.role != 'admin':
        return redirect(url_for('main.index'))
        
    spot_num = request.form.get('spot_number')
    username = request.form.get('username')
    
    spot = ParkingSpot.query.filter_by(spot_number=spot_num).first()
    user = User.query.filter_by(username=username).first()
    
    if not spot:
        flash(f'Spot {spot_num} not found.', 'danger')
        return redirect(url_for('main.admin'))
    if not user:
        flash(f'User {username} not found.', 'danger')
        return redirect(url_for('main.admin'))
        
    if spot.status != 'free':
        flash(f'Spot {spot.spot_number} is not free (Status: {spot.status}).', 'warning')
        return redirect(url_for('main.admin'))
        
    if not _vehicle_matches(user, spot):
        flash(_type_error(user, spot), 'warning')
        return redirect(url_for('main.admin'))

    # Check if user already parked
    active_session = ParkingSession.query.filter_by(user_id=user.id, end_time=None).first()
    if active_session:
        flash(f'User {user.username} already has a vehicle parked.', 'warning')
        return redirect(url_for('main.admin'))
        
    # Force assign
    spot.status = 'occupied'
    spot.occupied_by_user_id = user.id
    
    session = ParkingSession(user_id=user.id, spot_id=spot.id)
    db.session.add(session)
    db.session.commit()
    
    flash(f'Assigned {spot.spot_number} to {user.username}.', 'success')
    return redirect(url_for('main.admin'))
@bp.route('/toggle_spot/<int:spot_id>')
@login_required
def toggle_spot(spot_id):
    if current_user.role != 'admin':
        flash('Access denied.', 'danger')
        return redirect(url_for('main.index'))
        
    spot = ParkingSpot.query.get_or_404(spot_id)
    if spot.status == 'blocked':
        spot.status = 'free'
    elif spot.status == 'free':
        spot.status = 'blocked'
    else:
        # If occupied, we might want to force free or just block it?
        # For now, let's only allow blocking if it is free or already blocked.
        # Or force block (maintenance).
        flash('Cannot block an occupied spot directly. Unpark first.', 'warning')
        return redirect(url_for('main.admin'))
        
    db.session.commit()
    flash(f'Spot {spot.spot_number} status changed to {spot.status}', 'success')
    return redirect(url_for('main.admin'))

@bp.route('/admin/update_status/<int:spot_id>', methods=['POST'])
@login_required
def admin_update_status(spot_id):
    if current_user.role != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
        
    data = request.get_json()
    new_status = data.get('status')
    user_identifier = data.get('user_identifier')
    start_time_str = data.get('start_time')
    end_time_str = data.get('end_time')
    
    if new_status not in ['free', 'occupied', 'blocked', 'booked']:
        return jsonify({'error': 'Invalid status'}), 400
        
    spot = ParkingSpot.query.get_or_404(spot_id)
    user_info = None

    # Handle transitions
    if new_status == 'occupied':
        if not user_identifier:
            return jsonify({'error': 'User identification required for manual occupancy'}), 400
            
        user = User.query.filter(
            (User.username == user_identifier) | 
            (User.license_plate == user_identifier) | 
            (User.employee_id == user_identifier)
        ).first()
        if not user:
            return jsonify({'error': f'User "{user_identifier}" not found'}), 404
            
        # Parse times if provided
        start_time = datetime.utcnow()
        planned_end_time = None
        
        try:
            if start_time_str:
                start_time = _naive_utc(datetime.fromisoformat(start_time_str.replace('Z', '+00:00')))
            if end_time_str:
                planned_end_time = _naive_utc(datetime.fromisoformat(end_time_str.replace('Z', '+00:00')))
        except ValueError:
            return jsonify({'error': 'Invalid date format'}), 400

        if not _vehicle_matches(user, spot):
            return jsonify({'error': _type_error(user, spot)}), 400

        # Close any existing active session for THIS SPOT
        old_session = ParkingSession.query.filter_by(spot_id=spot.id, end_time=None).first()
        if old_session:
            old_session.end_time = datetime.utcnow()
            old_session.status = 'completed'
            
        # Also close any active session for THIS USER
        user_session = ParkingSession.query.filter_by(user_id=user.id, end_time=None).first()
        if user_session:
            user_session.end_time = datetime.utcnow()
            user_session.status = 'completed'
            # Free the spot the user is moving from
            if user_session.spot_id != spot.id:
                user_session.spot.status = 'free'
                user_session.spot.occupied_by_user_id = None
            
        spot.blocked_at = None
        spot.blocked_until = None
        spot.status = 'occupied'
        spot.occupied_by_user_id = user.id
        
        new_session = ParkingSession(
            user_id=user.id, 
            spot_id=spot.id,
            start_time=start_time,
            planned_end_time=planned_end_time
        )
        db.session.add(new_session)
        
        user_info = {
            'username': user.username,
            'license_plate': user.license_plate
        }
        
        # Notify admins of manual assignment
        admins = User.query.filter_by(role='admin').all()
        for admin in admins:
            notif = Notification(
                recipient_id=admin.id,
                message=f'Spot {spot.spot_number} has been manually assigned to {user.username}.'
            )
            db.session.add(notif)
        
    elif spot.status == 'occupied' and new_status != 'occupied':
        active_session = ParkingSession.query.filter_by(spot_id=spot.id, end_time=None).first()
        if active_session:
            active_session.end_time = datetime.utcnow()
            active_session.status = 'completed'
        spot.occupied_by_user_id = None
        spot.status = new_status
        # Clear potential block times if switching from occupied
        spot.blocked_at = None
        spot.blocked_until = None
    elif new_status == 'blocked':
        # Parse times if provided
        try:
            if start_time_str:
                spot.blocked_at = datetime.fromisoformat(start_time_str.replace('Z', '+00:00'))
            else:
                spot.blocked_at = datetime.utcnow()
                
            if end_time_str:
                spot.blocked_until = datetime.fromisoformat(end_time_str.replace('Z', '+00:00'))
            else:
                spot.blocked_until = None
        except ValueError:
            return jsonify({'error': 'Invalid date format'}), 400
            
        spot.status = 'blocked'
        spot.occupied_by_user_id = None
    else:
        spot.status = new_status
        # Clear block times if switching to free
        if new_status in ['free', 'booked']:
            spot.blocked_at = None
            spot.blocked_until = None
        
    db.session.commit()
    
    # Calculate fresh stats
    spots = ParkingSpot.query.all()
    all_free_cars = len([s for s in spots if s.spot_type == '4W' and s.status == 'free'])
    all_free_bikes = len([s for s in spots if s.spot_type == '2W' and s.status == 'free'])
    all_occupied = len([s for s in spots if s.status == 'occupied'])
    all_blocked = len([s for s in spots if s.status == 'blocked'])
    all_booked = len([s for s in spots if s.status == 'booked'])
    
    return jsonify({
        'success': True,
        'new_status': new_status,
        'user_info': user_info,
        'stats': {
            'free_cars': all_free_cars,
            'free_bikes': all_free_bikes,
            'occupied': all_occupied,
            'blocked': all_blocked,
            'booked': all_booked
        }
    })

@bp.route('/admin/user/add', methods=['POST'])
@login_required
def admin_add_user():
    if current_user.role != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
        
    data = request.form
    username = data.get('username')
    email = data.get('email')
    password = data.get('password')
    role = data.get('role', 'user')
    first_name = data.get('first_name')
    last_name = data.get('last_name')
    employee_id = data.get('employee_id')
    company = data.get('company')
    vehicle_type = data.get('vehicle_type')
    license_plate = data.get('license_plate')

    if User.query.filter_by(username=username).first():
        flash('Username already exists.', 'danger')
        return redirect(url_for('main.admin'))
    
    if User.query.filter_by(email=email).first():
        flash('Email already registered.', 'danger')
        return redirect(url_for('main.admin'))

    user = User(
        username=username,
        email=email,
        role=role,
        first_name=first_name,
        last_name=last_name,
        employee_id=employee_id,
        company=company,
        vehicle_type=vehicle_type,
        license_plate=license_plate
    )
    user.set_password(password)
    
    db.session.add(user)
    db.session.commit()
    
    flash(f'User {username} created successfully.', 'success')
    return redirect(url_for('main.admin'))

@bp.route('/admin/user/update/<int:user_id>', methods=['POST'])
@login_required
def admin_update_user(user_id):
    if current_user.role != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
        
    user = User.query.get_or_404(user_id)
    data = request.form
    
    user.username = data.get('username', user.username)
    user.email = data.get('email', user.email)
    user.first_name = data.get('first_name', user.first_name)
    user.last_name = data.get('last_name', user.last_name)
    user.employee_id = data.get('employee_id', user.employee_id)
    user.company = data.get('company', user.company)
    user.role = data.get('role', user.role)
    user.vehicle_type = data.get('vehicle_type', user.vehicle_type)
    user.license_plate = data.get('license_plate', user.license_plate)
    user.status = data.get('status', user.status)
    
    password = data.get('password')
    if password:
        user.set_password(password)
        
    db.session.commit()
    flash(f'User {user.username} updated successfully.', 'success')
    return redirect(url_for('main.admin'))

@bp.route('/admin/user/delete/<int:user_id>', methods=['POST'])
@login_required
def admin_delete_user(user_id):
    if current_user.role != 'admin':
        return jsonify({'error': 'Unauthorized'}), 403
        
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('Cannot delete yourself.', 'danger')
        return redirect(url_for('main.admin'))
        
    username = user.username
    # Free any spot the user holds, then remove their records
    for spot in ParkingSpot.query.filter_by(occupied_by_user_id=user.id):
        spot.status = 'free'
        spot.occupied_by_user_id = None
    ParkingSession.query.filter_by(user_id=user.id).delete()
    Notification.query.filter_by(recipient_id=user.id).delete()
    db.session.delete(user)
    db.session.commit()
    
    flash(f'User {username} deleted successfully.', 'success')
    return redirect(url_for('main.admin'))

