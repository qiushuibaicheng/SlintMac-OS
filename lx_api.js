// One LX context per operation. No native file, module, or socket bindings.
(function (meta, host, bytes, compress, digest, random, aes) {
  'use strict';
  let waiting = false, ready = null, handler = null, result, error = '', done = false, alerted = false;
  const events = Object.freeze({inited:'inited', request:'request', updateAlert:'updateAlert'});
  const stringify = JSON.stringify, parse = JSON.parse;
  const timers = new Map();
  let nextId = 0;
  function schedule(fn, delay, ...args) {
    if (timers.size >= 20 || typeof fn !== 'function') throw Error('timer');
    const id = ++nextId;
    timers.set(id, {fn, args, at: Date.now() + Math.min(1500, Math.max(0, Number(delay)||0))});
    return id;
  }
  function cleanHeaders(raw) {
    const out = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
    let n = 0;
    for (const k of Object.keys(raw)) {
      if (++n > 32) break;
      const v = raw[k];
      if (typeof v === 'string' || typeof v === 'number') out[String(k)] = String(v);
    }
    return out;
  }
  function formBody(form) {
    return Object.keys(form).slice(0, 64).map(k =>
      encodeURIComponent(String(k)) + '=' + encodeURIComponent(form[k] == null ? '' : String(form[k]))).join('&');
  }
  function http(url, options, cb) {
    if (typeof options === 'function') { cb=options; options={}; }
    let cancelled = false;
    Promise.resolve().then(() => {
      if (cancelled || typeof cb !== 'function') return;
      let response;
      try {
        if (typeof url !== 'string' || url.length > 4096 || !/^https?:\/\//i.test(url)) throw Error('url');
        const o = options && typeof options === 'object' ? options : {};
        const verb = String(o.method || 'get').toUpperCase();
        if (verb !== 'GET' && verb !== 'POST') throw Error('method');
        if (o.formData) throw Error('formData');
        const headers = cleanHeaders(o.headers);
        const timeout = Number(o.timeout);
        const spec = {
          method: verb, headers,
          timeout: Number.isFinite(timeout) && timeout > 0 ? Math.min(60000, Math.max(1, Math.trunc(timeout))) : 60000,
        };
        if (typeof o.body === 'string' && o.body) spec.body = o.body;
        else if (o.body instanceof Uint8Array) spec.body64 = o.body.toBase64();
        else if (o.body && typeof o.body === 'object') {
          if (o.body instanceof ArrayBuffer) spec.body64 = new Uint8Array(o.body).toBase64();
          else { spec.body = stringify(o.body); if (!headers['Content-Type'] && !headers['content-type']) spec.headers['Content-Type'] = 'application/json'; }
        }
        else if (o.form && typeof o.form === 'object') {
          spec.body = formBody(o.form);
          if (!headers['Content-Type'] && !headers['content-type']) spec.headers['Content-Type'] = 'application/x-www-form-urlencoded';
        }
        const data = parse(host(url, stringify(spec)));
        if (!data || !data.ok) throw Error((data && data.error) || 'request');
        response = {
          statusCode: data.status, statusMessage: data.statusText || '', headers: data.headers || {},
          bytes: data.bytes || 0, raw: data.raw ? buf(data.raw, 'base64') : null, body: data.body,
        };
      } catch (_) {
        cb.call(api, new Error('Request failed'), null, null);
        return;
      }
      cb.call(api, null, response, response.body);
    });
    return () => { cancelled = true; };
  }
  function bufBytes(value) {
    if (typeof value === 'string') return bytes(value, true);
    if (value instanceof Uint8Array) return value.toBase64();
    if (value instanceof ArrayBuffer) return new Uint8Array(value).toBase64();
    throw Error('buffer');
  }
  function aesEncrypt(input, mode, key, iv) {
    if (typeof mode !== 'string' || !/^aes-(128|192|256)-(cbc|ecb|ctr|cfb|ofb|gcm)$/.test(mode)) throw Error('mode');
    const result = parse(aes(stringify({data: bufBytes(input), mode, key: bufBytes(key), iv: iv == null ? '' : bufBytes(iv)})));
    if (!result || !result.ok) throw Error('aes');
    return buf(result.data, 'base64');
  }
  function buf(input, fmt='utf8') {
    if (typeof input !== 'string') return new Uint8Array(input);
    if (fmt==='hex') return Uint8Array.fromHex(input);
    if (fmt==='base64') return Uint8Array.fromBase64(input);
    return Uint8Array.fromBase64(bytes(input,true));
  }
  function str(input, fmt='utf8') {
    const value = buf(input);
    if (fmt==='hex') return value.toHex();
    if (fmt==='base64') return value.toBase64();
    return bytes(value.toBase64(),false);
  }
  const api = {
    env:'desktop', version:'2.0.0', currentScriptInfo:Object.freeze(meta), EVENT_NAMES:events,
    on(event, fn) {
      if (event !== events.request || typeof fn !== 'function') return Promise.reject(Error('event'));
      handler=fn;
      return Promise.resolve();
    },
    send(event, data) {
      if (event===events.inited && ready === null && data) ready=data;
      else if (event===events.updateAlert && !alerted) alerted=true;
      else return Promise.reject(Error('unsupported or repeated event'));
      // No automatic updates, external navigation, DevTools, or log forwarding.
      return Promise.resolve();
    },
    request:http,
    utils:{
      buffer:{from:buf,bufToString:str},
      crypto:{md5:s=>digest(str(s,'base64')),randomBytes:n=>buf(random(n),'base64'),aesEncrypt},
      zlib:{inflate:async v=>buf(compress(str(v,'base64'),false),'base64'),
            deflate:async v=>buf(compress(str(v,'base64'),true),'base64')}
    }
  };
  const noop=()=>{};
  Object.assign(globalThis,{lx:api,window:globalThis,self:globalThis,
    console:Object.fromEntries(('log warn error info debug trace group groupCollapsed groupEnd '+
      'dir dirxml table time timeEnd timeLog count countReset assert clear profile profileEnd timeStamp')
      .split(' ').map(k=>[k,noop])),
    setTimeout:schedule,clearTimeout:id=>timers.delete(id),
    atob:s=>Array.from(buf(s,'base64'),v=>String.fromCharCode(v)).join(''),
    btoa:s=>new Uint8Array(Array.from(s,c=>c.charCodeAt(0))).toBase64()});
  return function poll(input) {
    if (input) {
      waiting = true;
      const request=parse(input);
      const actions=ready?.sources?.[request.source]?.actions || [];
      if (!handler) return '{"error":"action"}';
      if (Array.isArray(request.actions)) {
        const jobs=request.actions.filter(a=>actions.includes(a));
        result={};
        Promise.all(jobs.map(async action=>{
          try {
            const value=await handler.call(api,{source:request.source,action,info:parse(stringify(request.info))});
            result[action]=value;
          } catch (_) {}
        })).then(()=>{done=true;});
      } else {
        if (!actions.includes(request.action)) return '{"error":"action"}';
        Promise.resolve().then(()=>handler.call(api,{source:request.source,action:request.action,info:request.info})).then(
          value=>{result=value; done=true;}, ()=>{error='rejected';});
      }
    }
    if (input) return '{"wait":0}';
    if (error) return stringify({error});
    if (done) return stringify({result});
    if (ready && handler && !input && !waiting) {
      const sources={};
      for (const [k,v] of Object.entries(ready.sources||{})) {
        if (v && v.type==='music' && Array.isArray(v.actions))
          sources[k]={actions:v.actions,qualitys:v.qualitys||[]};
      }
      return stringify({sources});
    }
    let delay=1600;
    for (const [id,t] of timers) {
      const ms=t.at-Date.now();
      if (ms<=0) {
        timers.delete(id);
        t.fn(...t.args);
        return '{"wait":0}';
      }
      delay=Math.min(ms,delay);
    }
    return timers.size ? stringify({wait:delay}) : '{"error":"incomplete"}';
  };
})

