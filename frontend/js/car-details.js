(function () {
  const root = document.getElementById('car-detail');
  const id = location.pathname.startsWith('/cars/')
    ? decodeURIComponent(location.pathname.split('/').filter(Boolean).pop() || '')
    : '';
  if (!root) return;
  if (!id) { root.innerHTML = '<div class="error-state"><strong>No vehicle selected.</strong><a class="button button-dark" href="/cars.html">Explore cars</a></div>'; return; }
  const yesNo = value => value === true ? 'Included' : value === false ? 'Not included' : '';
  const specRows = car => [
    ['Year', car.manufacturing_year], ['Engine', car.engine_capacity], ['Fuel type', car.fuel_type], ['Transmission', car.transmission],
    ['Seats', car.seating_capacity], ['Mileage', car.mileage], ['Category', car.vehicle_category], ['Air conditioning', yesNo(car.air_conditioning)],
    ['Power steering', yesNo(car.power_steering)], ['ABS', yesNo(car.abs)], ['Airbags', car.airbags], ['GPS', yesNo(car.gps)],
    ['Bluetooth', yesNo(car.bluetooth)], ['Parking sensors', yesNo(car.parking_sensors)], ['Reverse camera', yesNo(car.reverse_camera)], ['Music system', yesNo(car.music_system)],
  ].filter(([, value]) => value !== null && value !== undefined && value !== '');
  async function render() {
    try {
      const car = await API.request(`/api/cars/${encodeURIComponent(id)}`);
      document.title = `${car.name} · Vehicle details`;
      root.replaceChildren();
      const crumb = document.createElement('div'); crumb.className = 'detail-crumb'; crumb.innerHTML = '<a href="/cars.html">← Explore cars</a><span>VEHICLE PROFILE</span>'; root.append(crumb);
      const top = document.createElement('div'); top.className = 'detail-top';
      const media = document.createElement('section'); media.className = 'detail-media';
      const main = document.createElement('div'); main.className = 'detail-main-image';
      const image = document.createElement('img'); image.alt = `${car.brand} ${car.model}`; image.loading = 'eager';
      const photos = (car.images || []).slice().sort((a, b) => Number(b.is_primary) - Number(a.is_primary) || a.display_order - b.display_order);
      if (photos.length) image.src = photos[0].image_path; else main.classList.add('no-photo');
      image.onerror = () => { image.remove(); main.classList.add('no-photo'); };
      main.append(image); media.append(main);
      if (photos.length > 1) {
        const thumbs = document.createElement('div'); thumbs.className = 'detail-thumbs';
        photos.forEach(photo => { const thumb = document.createElement('button'); thumb.type = 'button'; thumb.setAttribute('aria-label', 'Show another vehicle photo'); const img = document.createElement('img'); img.src = photo.image_path; img.alt = ''; thumb.append(img); thumb.addEventListener('click', () => { image.src = photo.image_path; }); thumbs.append(thumb); });
        media.append(thumbs);
      }
      const info = document.createElement('section'); info.className = 'detail-info';
      const cat = document.createElement('p'); cat.className = 'eyebrow eyebrow-dark'; cat.textContent = car.vehicle_category || 'VEHICLE';
      const title = document.createElement('h1'); title.textContent = car.name;
      const subtitle = document.createElement('p'); subtitle.className = 'detail-subtitle'; subtitle.textContent = `${car.brand} ${car.model}${car.manufacturing_year ? ` · ${car.manufacturing_year}` : ''}`;
      const price = document.createElement('div'); price.className = 'detail-price'; price.innerHTML = `<strong>${API.escapeHTML(API.money(car.price_per_day))}</strong><span>/ day</span>`;
      const description = document.createElement('p'); description.className = 'detail-description'; description.textContent = car.description || '';
      const details = document.createElement('div'); details.className = 'detail-quick-specs';
      [[car.transmission, 'TRANSMISSION'], [car.fuel_type, 'FUEL'], [car.seating_capacity ? `${car.seating_capacity} seats` : '', 'CAPACITY']].filter(item => item[0]).forEach(([value, label]) => { const item = document.createElement('span'); item.innerHTML = `<small>${API.escapeHTML(label)}</small><b>${API.escapeHTML(value)}</b>`; details.append(item); });
      const book = document.createElement('a'); book.className = 'button'; book.href = '#detail-booking'; book.textContent = 'Check dates ↓';
      const deposit = document.createElement('small'); deposit.className = 'detail-deposit';
      deposit.textContent = car.security_deposit_configured
        ? `Security Deposit: ${API.money(car.security_deposit)} · Refundable after returning the car to the owner.`
        : 'Security deposit is not configured for this vehicle yet — booking unavailable.';
      info.append(cat, title, subtitle, price);
      if (car.description) info.append(description);
      info.append(details, book, deposit); top.append(media, info); root.append(top);
      const bookingSection = document.createElement('section'); bookingSection.className = 'detail-booking'; bookingSection.id = 'detail-booking';
      bookingSection.innerHTML = '<div><p class="eyebrow eyebrow-dark">PLAN YOUR RENTAL</p><h2>Check dates and estimate.</h2><p class="detail-booking-copy">The amount shown is an estimate. The team confirms your request and final charges.</p></div>';
      const bookingForm = document.createElement('form'); bookingForm.className = 'detail-booking-form';
      bookingForm.innerHTML = '<label>Pickup date &amp; time<input name="pickup" type="datetime-local" required></label><label>Return date &amp; time<input name="return" type="datetime-local" required></label><div class="detail-quote" aria-live="polite"><span>Rental estimate</span><strong>Choose your trip dates</strong></div><p class="detail-date-status" role="status"></p><button class="button" type="submit" disabled>Request this car <span>→</span></button>';
      bookingSection.append(bookingForm); root.append(bookingSection);
      const tripParams = new URLSearchParams(location.search);
      const pickupInput = bookingForm.elements.pickup; const returnInput = bookingForm.elements.return;
      if (tripParams.has('pickup')) pickupInput.value = tripParams.get('pickup');
      if (tripParams.has('return')) returnInput.value = tripParams.get('return');
      const setDateMinimums = () => {
        const minimum = API.inputInTimezone(new Date(Date.now() + 60000).toISOString());
        pickupInput.min = minimum;
        returnInput.min = pickupInput.value || minimum;
      };
      setDateMinimums();
      if (window.siteSettingsReady) window.siteSettingsReady.then(setDateMinimums);
      const dateStatus = bookingForm.querySelector('.detail-date-status'); const quoteSummary = bookingForm.querySelector('.detail-quote'); const submit = bookingForm.querySelector('button[type="submit"]');
      async function updateQuote() {
        submit.disabled = true; dateStatus.textContent = '';
        if (!pickupInput.value || !returnInput.value || returnInput.value <= pickupInput.value) { quoteSummary.innerHTML = '<span>Rental estimate</span><strong>Choose valid pickup and return dates</strong>'; return; }
        returnInput.setCustomValidity('');
        const query = new URLSearchParams({ pickup_at: API.isoInTimezone(pickupInput.value), return_at: API.isoInTimezone(returnInput.value) });
        try {
          const [quote, checkedCar] = await Promise.all([API.request(`/api/cars/${encodeURIComponent(car.public_id)}/quote?${query}`), API.request(`/api/cars/${encodeURIComponent(car.public_id)}?${query}`)]);
          const depositText = quote.security_deposit_configured ? API.money(quote.security_deposit) : 'Not configured';
          const totalText = quote.total_payable_estimate !== null && quote.total_payable_estimate !== undefined
            ? API.money(quote.total_payable_estimate)
            : 'Unavailable';
          quoteSummary.innerHTML = `<div class="quote-split"><div class="quote-metric"><span>Rental Amount · ${API.escapeHTML(quote.estimated_billing_units)}</span><strong>${API.escapeHTML(API.money(quote.rental_amount_estimate))}</strong></div><div class="quote-metric quote-deposit"><span>Security Deposit</span><strong>${API.escapeHTML(depositText)}</strong><small class="deposit-refund-note">Refundable after returning the car to the owner.</small></div></div><div class="quote-total-row"><span>Total Payable</span><strong>${API.escapeHTML(totalText)}</strong></div>`;
          if (!quote.security_deposit_configured) {
            dateStatus.textContent = 'This vehicle cannot be booked yet because its security deposit is not configured.';
          } else if (checkedCar.available_for_dates) {
            dateStatus.textContent = 'This vehicle is available for your selected dates. Your request still needs team confirmation.';
            submit.disabled = false;
          } else {
            const next = checkedCar.next_available_at || checkedCar.expected_return_at;
            const nextLabel = next ? ` Next available: ${new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: window.businessTimezone || 'Asia/Kolkata' }).format(new Date(next))}.` : '';
            dateStatus.textContent = `This vehicle is unavailable for those dates.${nextLabel} Try another time.`;
          }
        } catch (error) { quoteSummary.innerHTML = `<span>Rental estimate</span><strong>${API.escapeHTML(error.message)}</strong>`; }
      }
      pickupInput.addEventListener('change', () => { returnInput.min = pickupInput.value; if (returnInput.value && returnInput.value <= pickupInput.value) returnInput.value = ''; updateQuote(); });
      returnInput.addEventListener('change', updateQuote);
      bookingForm.addEventListener('submit', event => {
        event.preventDefault(); if (!bookingForm.reportValidity() || submit.disabled) return;
        const params = new URLSearchParams({ car_public_id: car.public_id, pickup: pickupInput.value, return: returnInput.value });
        if (tripParams.has('location')) params.set('location', tripParams.get('location'));
        window.location.href = `/booking.html?${params}`;
      });
      if (pickupInput.value && returnInput.value) updateQuote();
      const specs = specRows(car);
      if (specs.length) {
        const section = document.createElement('section'); section.className = 'detail-spec-section'; section.innerHTML = '<p class="eyebrow eyebrow-dark">VEHICLE INFORMATION</p><h2>Made for the miles.</h2>';
        const grid = document.createElement('div'); grid.className = 'spec-grid';
        specs.forEach(([label, value]) => { const row = document.createElement('div'); row.className = 'spec-item'; const key = document.createElement('span'); key.textContent = label; const val = document.createElement('strong'); val.textContent = value; row.append(key, val); grid.append(row); });
        section.append(grid); root.append(section);
      }
      const features = [...(car.additional_features || [])];
      if (features.length) { const section = document.createElement('section'); section.className = 'feature-strip'; section.innerHTML = '<p class="eyebrow">ADDITIONAL FEATURES</p>'; const list = document.createElement('div'); list.className = 'feature-pills'; features.forEach(value => { const pill = document.createElement('span'); pill.textContent = value; list.append(pill); }); section.append(list); root.append(section); }
    } catch (error) {
      root.innerHTML = `<div class="error-state"><strong>Vehicle details could not be loaded.</strong><span>${API.escapeHTML(error.message)}</span><a class="button button-dark" href="/cars.html">Return to the fleet</a></div>`;
    }
  }
  render();
})();
