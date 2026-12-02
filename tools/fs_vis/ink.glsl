// ink: the cover's colours poured into water. the music stirs it, the
// bass pushes out from the middle.

vec3 feed(vec2 uv) {
    return vec3(0.0);
}

vec3 show(vec2 uv) {
    float m = look.x;
    float kick = beat.x * m;
    vec2 p = centred(uv) * 1.55;
    float t = clock.y * 0.085;
    p *= 1.0 - 0.07 * kick * exp(-dot(p, p) * 0.9);

    vec2 q = vec2(fbm(p + vec2(0.0, t)),
                  fbm(p + vec2(5.2, 1.3) - vec2(t * 0.8, 0.0)));
    vec2 r = vec2(fbm(p + 2.8 * q + vec2(1.7, 9.2) + 0.55 * t),
                  fbm(p + 2.8 * q + vec2(8.3, 2.8) - 0.45 * t));
    float f = fbm(p + 2.4 * r);

    vec3 c = mix(col_d.rgb * 0.5, col_a.rgb, ease(f * 1.5 - 0.2));
    c = mix(c, col_b.rgb, ease(length(q) * 1.35 - 0.35));
    c = mix(c, col_c.rgb, 0.8 * ease(r.x * 1.9 - 0.6));
    // deep veins between the folds, light along their crests
    float fold = abs(f - 0.5) * 2.0;
    c *= 0.16 + 1.05 * ease(fold * 1.5 + 0.12);
    float crest = ease((f - 0.60) * 5.0);
    c += crest * (0.10 + 0.55 * audio.z) * mix(col_c.rgb, vec3(1.0), 0.5);

    vec2 e = uv - 0.5;
    c *= 1.0 - 0.75 * dot(e, e);
    return c * (0.66 + 0.30 * audio.w + 0.10 * kick);
}
