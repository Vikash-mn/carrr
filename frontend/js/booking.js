(function () {
  const form = document.getElementById('booking-form');
  if (!form) return;
  const params = new URLSearchParams(location.search);
  const carPublicId = params.get('car_public_id');
  const carBox = document.getElementById('booking-car');
  const quoteBox = document.getElementById('quote-box');
  const errorBox = document.getElementById('booking-error');
  const pickup = form.elements.pickup_datetime;
  const returns = form.elements.return_datetime;
  let car;
  const setDateMinimums = () => {
    const minimum = API.inputInTimezone(new Date(Date.now() + 60000).toISOString());
    pickup.min = minimum;
    returns.min = pickup.value || minimum;
  };
  setDateMinimums();
  if (window.siteSettingsReady) window.siteSettingsReady.then(setDateMinimums);
  pickup.addEventListener('change', () => { returns.min = pickup.value; if (returns.value <= pickup.value) returns.value = ''; refreshQuote(); });
  returns.addEventListener('change', refreshQuote);
  async function refreshQuote() {
    quoteBox.innerHTML = '<span>Rental estimate</span><strong>Calculating…</strong><small>Estimate only. Deposit and final charges are confirmed by the team.</small>';
    if (!car || !pickup.value || !returns.value || returns.value <= pickup.value) { quoteBox.innerHTML = '<span>Rental estimate</span><strong>Enter your dates to calculate</strong><small>Estimate only. Deposit and final charges are confirmed by the team.</small>'; return; }
    try {
      const query = new URLSearchParams({ pickup_at: API.isoInTimezone(pickup.value), return_at: API.isoInTimezone(returns.value) });
      const quote = await API.request(`/api/cars/${encodeURIComponent(car.public_id)}/quote?${query}`);
      quoteBox.innerHTML = `<span>Estimated rental · ${API.escapeHTML(quote.estimated_billing_units)}</span><strong>${API.escapeHTML(API.money(quote.rental_amount_estimate))}</strong><small>Estimate only${quote.security_deposit ? ` · security deposit ${API.escapeHTML(API.money(quote.security_deposit))} shown separately` : ''}. Final charges are confirmed by the team.</small>`;
    } catch (error) {
      quoteBox.innerHTML = `<span>Rental estimate</span><strong>${API.escapeHTML(error.message)}</strong><small>Check the dates and try again.</small>`;
    }
  }
  if (!carPublicId) { carBox.innerHTML = '<p class="inline-error">Choose a vehicle before sending a booking request.</p><a class="button button-dark" href="/cars.html">Explore cars</a>'; form.hidden = true; return; }
  API.request(`/api/cars/${encodeURIComponent(carPublicId)}`).then(data => {
    car = data;
    const imagePath = car.primary_image;
    carBox.innerHTML = `<p class="eyebrow eyebrow-dark">YOUR VEHICLE</p>${imagePath ? `<img src="${API.escapeHTML(imagePath)}" alt="${API.escapeHTML(car.brand)} ${API.escapeHTML(car.model)}">` : '<div class="booking-car-placeholder"><span>◉</span></div>'}<div class="booking-car-name"><span>${API.escapeHTML(car.brand)}</span><h2>${API.escapeHTML(car.name)}</h2><strong>${API.escapeHTML(API.money(car.price_per_day))}<small> / day</small></strong></div>`;
    if (params.has('pickup')) pickup.value = params.get('pickup');
    if (params.has('return')) returns.value = params.get('return');
    if (params.has('location')) form.elements.pickup_location.value = params.get('location');
    setDateMinimums();
    refreshQuote();
  }).catch(error => { carBox.innerHTML = `<p class="inline-error">${API.escapeHTML(error.message)}</p><a class="button button-dark" href="/cars.html">Explore cars</a>`; form.hidden = true; });

  form.addEventListener('submit', async event => {
    event.preventDefault(); errorBox.hidden = true;
    if (!form.reportValidity()) return;
    if (returns.value <= pickup.value) { returns.setCustomValidity('Return must be after pickup.'); returns.reportValidity(); return; }
    returns.setCustomValidity('');
    const payload = {
      car_public_id: carPublicId, customer_name: form.elements.customer_name.value.trim(), phone: form.elements.phone.value.trim(),
      email: form.elements.email.value.trim(), pickup_location: form.elements.pickup_location.value.trim(),
      pickup_datetime: API.isoInTimezone(pickup.value), return_datetime: API.isoInTimezone(returns.value), message: form.elements.message.value.trim() || null,
    };
    const button = form.querySelector('[type="submit"]'); button.disabled = true; button.innerHTML = '<span class="loader loader-light"></span> Sending request';
    try {
      const result = await API.request('/api/bookings', { method: 'POST', body: JSON.stringify(payload) });
      form.innerHTML = `<div class="booking-success"><span class="success-mark">✓</span><p class="eyebrow eyebrow-dark">REQUEST RECEIVED</p><h2>Your request is in.</h2><p>We have saved the booking request for <strong>${API.escapeHTML(result.car_name)}</strong>. It is pending until the team reviews and confirms it.</p><div class="reference-box"><span>BOOKING REFERENCE</span><strong>${API.escapeHTML(result.booking_reference)}</strong></div><p class="estimate-note">Estimated rental: ${API.escapeHTML(API.money(result.rental_amount_estimate))}. This is an estimate, not a confirmed final charge.</p><a class="button button-dark" href="/track-booking.html">Track my booking <span>→</span></a><a class="text-link" href="/cars.html">Back to the fleet</a></div>`;
    } catch (error) {
      errorBox.textContent = error.message; errorBox.hidden = false; button.disabled = false; button.innerHTML = 'Submit booking request <span>→</span>';
    }
  });
})();
