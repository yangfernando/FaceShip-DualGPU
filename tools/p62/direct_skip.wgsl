    // Outside primary ownership the layer reads only Met.record and Met.t.
    // The full reference bounce has already run, and the real primary bounce
    // never indexes these rows. Keep original shading for material relief and
    // all global 8x8 openness probes, independent of the current split.
    let p62_probe = (id.x & 7u) == 3u && (id.y & 7u) == 3u;
    if (p62_remote && !p62_probe && !made_of) {
        textureStore(out_shade, id.xy, vec4<f32>(1.0, 0.0, 0.0, 0.0));
        textureStore(out_highlight, id.xy, vec4<f32>(0.0, 0.0, 0.0, 1.0));
        met[at] = Met(hit.record, hit.prim, pack2x16unorm(hit.bary), 0u, hit.t);
        if (p62_count) { atomicAdd(&layer_work[4], 1u); }
        return;
    }
    if (p62_count) {
        atomicAdd(&layer_work[5], 1u);
        if (p62_remote) { atomicAdd(&layer_work[6], 1u); }
    }
