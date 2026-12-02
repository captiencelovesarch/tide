// bloom: a ring of petals shaped by the spectrum, mirrored six ways.
// every beat stamps the ring's outline into the picture, and what was
// stamped keeps travelling outward, turning as it goes.

const float WEDGES = 6.0;

// how far (pixels, + is outside) uv is from the petal ring, and where
// across its wedge it sits (0..1)
float petal(vec2 uv, out float x) {
    vec2 p = centred(uv);
    float wedge = TAU / WEDGES;
    float af = abs(mod(atan(p.y, p.x) + beat.w, wedge) - wedge * 0.5);
    x = af / (wedge * 0.5);
    float lvl = spec_at(x * 0.80 + 0.02);
    float r0 = 0.075 + 0.03 * audio.x + 0.15 * lvl;
    return (length(p) - r0) * res.y;
}

vec3 feed(vec2 uv) {
    float dt = clock.z;
    float m = look.x;
    vec2 p = centred(uv);
    float r = length(p);
    float wedge = TAU / WEDGES;
    float af = abs(mod(atan(p.y, p.x) + beat.w, wedge) - wedge * 0.5);

    // where this light was a frame ago: nearer the middle, turned a bit.
    // one wedge is read, the rest are its reflections
    float grow = exp((0.50 + 0.9 * beat.x * m) * dt);
    float turn = dt * (0.22 * sin(clock.x * 0.11) + 0.35 * (audio.y - 0.2)) * (0.4 + 1.6 * r);
    float ap = af - turn - beat.w + wedge * 0.5;
    vec3 old = prev_at(uncentred(vec2(cos(ap), sin(ap)) * (r / grow)));
    old *= exp(-dt / 1.3);
    old = max(old - 0.03 * dt, 0.0);

    float x;
    float px = petal(uv, x);
    float lvl = spec_at(x * 0.80 + 0.02);
    vec3 tint = pal(clock.x * 0.26 + x * 0.20);
    // a glow leaves the ring all the time, faint between beats
    float rim = exp(-max(px, 0.0) / 7.0) * step(0.0, px);
    float push = 0.08 + 0.40 * lvl * lvl + 0.70 * beat.x * (0.35 + 0.65 * lvl);
    vec3 c = mix(old, tint * min(push, 1.0), rim);
    // and on the hit itself, the outline
    float stamp = (1.0 - smoothstep(1.0, 3.0, abs(px))) * smoothstep(0.55, 0.9, beat.x);
    return mix(c, mix(tint, vec3(1.0), 0.35), stamp);
}

vec3 show(vec2 uv) {
    vec3 c = prev_at(uv);
    vec2 p = centred(uv);
    float r = length(p);
    // the far light thins out before it reaches the corners
    c *= 1.0 - smoothstep(0.35, 0.95, r) * 0.5;
    c += col_d.rgb * (0.05 + 0.12 * exp(-r * 2.6));
    // the ring as it is right now, drawn fresh so it stays sharp
    float x;
    float px = petal(uv, x);
    float lvl = spec_at(x * 0.80 + 0.02);
    vec3 tint = pal(clock.x * 0.26 + x * 0.20);
    float core = 1.0 - smoothstep(0.8, 2.4, abs(px));
    float halo = exp(-px * px / 80.0) * 0.35;
    c += mix(tint, vec3(1.0), 0.35) * (core + halo) * (0.45 + 0.55 * lvl);
    // inside it, a quiet light that swells with the bass
    c += pal(clock.x * 0.26 + 0.5) * exp(-r * r * 150.0) * (0.14 + 0.40 * audio.x);
    return c;
}
