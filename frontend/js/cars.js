(function () {
  const form = document.getElementById('filters');
  const grid = document.getElementById('car-results');
  if (!form || !grid) return;
  const params = new URLSearchParams(window.location.search);
  const pickupLocation = params.get('location') || '';
  let page = Number(params.get('page') || 1);
  let choicesLoaded = false;
  ['q', 'category', 'transmission', 'fuel_type', 'seats', 'sort', 'air_conditioning', 'min_price', 'max_price'].forEach(key => { if (params.has(key) && form.elements[key]) form.elements[key].value = params.get(key); });
  if (params.has('features')) form.elements.features.value = params.getAll('features').join(', ');
  if (params.has('pickup')) form.elements.pickup.value = params.get('pickup');
  if (params.has('return')) form.elements.return.value = params.get('return');
  const setDateMinimums = () => {
    const minimum = API.inputInTimezone(new Date(Date.now() + 60000).toISOString());
    form.elements.pickup.min = minimum;
    form.elements.return.min = form.elements.pickup.value || minimum;
  };
  setDateMinimums();
  if (window.siteSettingsReady) window.siteSettingsReady.then(setDateMinimums);
  form.elements.pickup.addEventListener('change', () => { form.elements.return.min = form.elements.pickup.value; });
  const setValues = (select, values) => {
    const selected = select.value;
    const label = select.options[0].textContent;
    select.replaceChildren(new Option(label, ''));
    [...new Set(values.filter(Boolean))].sort((a, b) => String(a).localeCompare(String(b))).forEach(value => select.add(new Option(value, value)));
    if ([...select.options].some(option => option.value === selected)) select.value = selected;
  };
  async function loadCars() {
    grid.innerHTML = '<div class="loading-state"><span class="loader"></span>Loading vehicles</div>';
    const data = new URLSearchParams();
    const q = form.elements.q.value.trim();
    if (q) data.set('q', q);
    ['category', 'transmission', 'fuel_type', 'seats', 'sort', 'air_conditioning', 'min_price', 'max_price'].forEach(key => { if (form.elements[key].value) data.set(key, form.elements[key].value); });
    form.elements.features.value.split(',').map(value => value.trim()).filter(Boolean).forEach(value => data.append('features', value));
    const pickup = form.elements.pickup.value;
    const returns = form.elements.return.value;
    if (pickup && returns) {
      if (returns <= pickup) { grid.innerHTML = '<div class="inline-error">Return time must be after pickup time.</div>'; return; }
      data.set('pickup_at', API.isoInTimezone(pickup)); data.set('return_at', API.isoInTimezone(returns));
      document.getElementById('date-note').textContent = 'Availability shown for your selected dates.';
    } else document.getElementById('date-note').textContent = pickup || returns ? 'Enter both pickup and return times to check availability.' : '';
    try {
      data.set('page', String(page)); data.set('page_size', '12');
      const result = await API.request(`/api/cars?${data.toString()}`);
      const cars = result.items;
      if (!choicesLoaded) {
        setValues(form.elements.category, result.filters.categories || []);
        setValues(form.elements.transmission, result.filters.transmissions || []);
        setValues(form.elements.fuel_type, result.filters.fuel_types || []);
        choicesLoaded = true;
        ['category', 'transmission', 'fuel_type'].forEach(key => { if (params.has(key)) form.elements[key].value = params.get(key); });
        setValues(document.getElementById('recommendation-form').elements.category, result.filters.categories || []);
      }
      const count = document.getElementById('results-count');
      count.textContent = `${result.total} vehicle${result.total === 1 ? '' : 's'} found`;
      document.getElementById('page-label').textContent = `Page ${result.page} of ${result.total_pages}`;
      document.getElementById('previous-page').disabled = page <= 1;
      document.getElementById('next-page').disabled = page >= result.total_pages;
      grid.replaceChildren();
      if (!cars.length) {
        const empty = document.createElement('div'); empty.className = 'empty-state';
        empty.innerHTML = '<span class="empty-wheel">◉</span><h3>No vehicles match these filters.</h3><p>Try changing the search or clearing some filters.</p><button class="button button-dark" type="button">Clear filters</button>';
        empty.querySelector('button').addEventListener('click', () => { form.reset(); form.elements.sort.value = 'recommended'; loadCars(); });
        grid.append(empty); return;
      }
      cars.forEach(car => {
        const card = window.createCarCard(car);
        const detailUrl = new URLSearchParams();
        if (pickup) detailUrl.set('pickup', pickup);
        if (returns) detailUrl.set('return', returns);
        if (pickupLocation) detailUrl.set('location', pickupLocation);
        if (detailUrl.size) card.querySelectorAll('a[href^="/cars/"]').forEach(link => { link.href += `?${detailUrl.toString()}`; });
        grid.append(card);
      });
    } catch (error) {
      grid.innerHTML = `<div class="error-state"><strong>We couldn't load the fleet.</strong><span>${API.escapeHTML(error.message)}</span><button class="button button-dark" type="button">Retry</button></div>`;
      grid.querySelector('button').addEventListener('click', loadCars);
      document.getElementById('results-count').textContent = 'Vehicles unavailable';
    }
  }
  form.addEventListener('submit', event => { event.preventDefault(); page = 1; loadCars(); });
  form.addEventListener('reset', () => setTimeout(() => { page = 1; form.elements.sort.value = 'recommended'; loadCars(); }, 0));
  document.getElementById('previous-page').addEventListener('click', () => { if (page > 1) { page -= 1; loadCars(); } });
  document.getElementById('next-page').addEventListener('click', () => { page += 1; loadCars(); });
  document.getElementById('recommendation-form').addEventListener('submit', async event => {
    event.preventDefault();
    const host = document.getElementById('recommendation-results');
    const pickup = form.elements.pickup.value; const returns = form.elements.return.value;
    if (!pickup || !returns || returns <= pickup) { host.textContent = 'Choose valid pickup and return times in the filters above first.'; return; }
    const recommendation = event.currentTarget;
    const features = recommendation.elements.features.value.split(',').map(value => value.trim()).filter(Boolean);
    const payload = {
      pickup_datetime: API.isoInTimezone(pickup), return_datetime: API.isoInTimezone(returns),
      budget: recommendation.elements.budget.value || null,
      category: recommendation.elements.category.value || null,
      minimum_seats: recommendation.elements.minimum_seats.value || null,
      fuel_type: recommendation.elements.fuel_type.value.trim() || null,
      transmission: recommendation.elements.transmission.value.trim() || null,
      features,
    };
    host.textContent = 'Finding available matches…';
    try {
      const match = await API.request('/api/cars/recommendations', { method: 'POST', body: JSON.stringify(payload) });
      host.replaceChildren();
      const renderGroup = (title, items) => {
        if (!items.length) return;
        const heading = document.createElement('h3'); heading.textContent = title; host.append(heading);
        items.forEach(item => {
          const card = window.createCarCard(item.car);
          const reasons = document.createElement('p'); reasons.className = 'match-reasons';
          reasons.textContent = `${item.match_score}% match · ${item.match_reasons.join(' · ')}`;
          card.querySelector('.car-card-body').append(reasons); host.append(card);
        });
      };
      renderGroup('Recommended vehicles', match.recommendations);
      renderGroup('Closest available alternatives', match.alternatives);
      if (!match.recommendations.length && !match.alternatives.length) host.textContent = 'No vehicles are available for those dates.';
    } catch (error) { host.textContent = error.message; }
  });
  loadCars();
})();
