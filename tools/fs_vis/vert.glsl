#version 440

layout(location = 0) in vec2 pos;
layout(location = 0) out vec2 v_uv;

layout(std140, binding = 0) uniform buf {
    mat4 corr;
    vec4 res;
    vec4 clock;
    vec4 audio;
    vec4 beat;
    vec4 col_a;
    vec4 col_b;
    vec4 col_c;
    vec4 col_d;
    vec4 look;
    vec4 veil;
    vec4 strips;
    vec4 box0;
    vec4 box1;
    vec4 box2;
};

void main() {
    v_uv = pos * 0.5 + 0.5;
    gl_Position = corr * vec4(pos, 0.0, 1.0);
}
