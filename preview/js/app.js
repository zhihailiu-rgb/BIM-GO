/* GLB 本地预览工具（BIM 版）—— Three.js r128 全局版，离线可用
 * 功能：本地 GLB/GLTF 加载、轨道控制、IBL 灯光、线框、自动旋转、网格/坐标轴、
 *       包围盒、骨架、动画、模型信息、截图；
 *       + 构件筛选树（多级复选框显隐）、剖切（单面/剖切盒）、
 *         点击拾取+属性面板、距离测量、隔离/聚焦、分解视图、透明透视(X光)；
 *       + 多维度筛选（楼层/专业/层级，可叠加显隐过滤）；
 *       + 构件树行内「导出该层级」为独立 GLB；整模导出压缩（贴图降采样+JPEG）。
 * 作者：刘志海 lzh11233@163.com
 */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };

  // 部分嵌入式预览环境会屏蔽/永不触发 window.FileReader.onloadend，
  // 导致 GLTFExporter 的二进制导出回调（onDone）永远不执行、既不报错也不弹下载。
  // 这里探测原生 FileReader 是否可用；若不可用，则用 Blob.arrayBuffer() 兜底替换，确保导出可完成。
  function installFileReaderFallback() {
    try {
      if (typeof Blob === 'undefined' || !Blob.prototype.arrayBuffer) return;
      var probe = new Blob(['x']);
      var fr = new FileReader();
      var fired = false;
      fr.onloadend = function () { fired = true; };
      fr.readAsArrayBuffer(probe);
      setTimeout(function () {
        if (fired || window.__frShimmed) return;     // 原生可用，无需替换
        window.__frShimmed = true;
        console.warn('GLB工具：原生 FileReader 在当前预览环境不可用，已启用 Blob 兜底实现');
        function abToDataURL(buf) {
          var bytes = new Uint8Array(buf), bin = '', chunk = 0x8000;
          for (var i = 0; i < bytes.length; i += chunk) {
            bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
          }
          return 'data:application/octet-stream;base64,' + btoa(bin);
        }
        function FRShim() { this.result = null; this.onloadend = null; this.onerror = null; }
        FRShim.prototype.readAsArrayBuffer = function (blob) {
          var self = this;
          blob.arrayBuffer().then(function (buf) { self.result = buf; if (self.onloadend) self.onloadend({ target: self }); })
            .catch(function (e) { if (self.onerror) self.onerror({ target: self, error: e }); });
        };
        FRShim.prototype.readAsDataURL = function (blob) {
          var self = this;
          blob.arrayBuffer().then(function (buf) { self.result = abToDataURL(buf); if (self.onloadend) self.onloadend({ target: self }); })
            .catch(function (e) { if (self.onerror) self.onerror({ target: self, error: e }); });
        };
        window.FileReader = FRShim;
      }, 800);
    } catch (e) { /* 忽略探测异常 */ }
  }


  // ---- 全局对象 ----
  var renderer, scene, camera, controls, clock, raycaster, mouse;
  var currentModel = null;
  var mixer = null, actions = [], currentAction = null, isPlaying = false;
  var skeletonHelper = null, bboxHelper = null, shadowPlane = null, selectionHelper = null, groundGlow = null;
  var envTex = null;
  var perfMode = false;  // v3.26.0：大模型性能模式（关阴影 + 1× 像素比）
  var ambient, hemi, dirLight, fillLight, gridHelper, axesHelper;
  var gltfLoader, dracoLoader;

  // 新功能状态
  var bounds = null, modelMaxDim = 1;                 // 模型世界包围盒与最大尺寸
  var _sceneRadius = 0;                              // v3.38.0：模型包围球半径（世界坐标，居中原点）
  var _sceneBox = null;                              // v3.38.1：居中后的模型 AABB（供动态 near 精确求相机到模型的距离）
  var treeNodes = {};                                // treeId -> Object3D
  var groupRows = {};                                // 维度视图合成目录 groupKey -> Mesh[]（父级目录导出用）
  var clipPlanes = [], clipMode = 'off', clipHelper = null;
  var selectedObject = null, selectedRow = null, isolateActive = false;
  var _lastPick = null;   // v3.39.1：同位置连续点击循环选择（记录 x/y/时间/序号）
  var measureMode = false, measurePoints = [], measurements = [];
  var explodeTargets = [], explodeSpread = 1, ghostStore = null;
  var currentClips = [], lastLoadedBytes = 0;          // 导出所需：动画片段与原始字节数
  var emissiveFixOn = true;                             // 烘焙光照修复：抑制被当作 emissive 的 lightmap 洗色
  var emissiveOrig = [];                                // 记录被修复材质的原始 emissive，便于开关切换
  var colorMode = 'material';                           // 颜色模式：material(渲染色) / source(Revit原色) / neutral(中性灰)
  var colorOrig = [];                                   // 记录材质原始 color，切换时还原
  var colorOverrides = {};                              // 按 element_id 覆盖颜色：{ '3697638': '#0a6cff' }
  var clonedMats = {};                                  // 已克隆材质的 mesh，避免重复克隆
  var origMatsByMesh = {};                              // mesh.uuid -> 原始材质（清除覆盖时还原）
  var colorOverrideHits = {};                           // 本次命中的覆盖 {eid: color}，用于诊断
  var currentTreeMode = 'family';  // 构件树维度视图：family=项目浏览器 / discipline=专业 / system=MEP系统 / floor=楼层（v2.9：移除无层级的"构件"原始视图，默认项目浏览器；真实属性优先）
  var dimMeta = { floors: [], discs: [], levels: [], systems: [] };
  var dimCounts = { f: {}, d: {}, l: {} };
  var searchQuery = '';
  // v3.32.0：专业/系统页签筛选时，管井按「可见性」组勾选联动显隐（不新增筛选入口）
  var WELL_PROFILE_KEYS = ['污', '废', '给', '雨', '燃', '电', '消'];
  // 系统类型（或分类）→ 可见性专业项（消防前缀规则先于给水，避免「消火栓给水」被当成生活给水）
  var WELL_TYPE_RULES = [
    [/污水/, '污'],
    [/废水/, '废'],
    [/雨水/, '雨'],
    [/喷淋|消火栓|消防/, '消'],
    [/给水|冷水|热水/, '给'],
    [/燃气|煤气|天然气/, '燃'],
    [/电气|强电|弱电|照明|桥架|电缆|通信|配电/, '电']
  ];
  // 系统类型缺失时（旧模型 / '$'）回退：系统名称前缀 → 可见性专业项
  var WELL_PREFIX_RULES = [
    [/^W\b|^W\s*\d/i, '污'],
    [/^F\b|^F\s*\d/i, '废'],
    [/^Y\b|^Y\s*\d/i, '雨'],
    [/^XH\b|^Xs\b|^ZP\b/i, '消'],
    [/^J\b|^J\s*\d|^Jz\b/i, '给'],
    [/^ZJ\b|^RG\b|^RH\b/i, '燃'],
    [/^TX\b|^LD\b/i, '电']
  ];
  // 惰性构建（v2.9）：大数据量构件树按需展开，避免上万 DOM 节点卡死。
  var LAZY_LIMIT = 300;                                 // 超过此数量的子节点延迟到展开时建
  var lazyBuilders = {};                                // lazyKey -> function 延迟建子函数
  // v3.7.3：DOM 元素没有 .uuid（那是 THREE.Object3D 的属性），旧代码用 kids.uuid
  // 作 key 得到 undefined，所有分组互相覆盖 → 展开无下级。改用自增唯一 key。
  var lazySeq = 0;
  function nextLazyKey() { return 'lz' + (++lazySeq); }
  var treeItemCount = 0;                                // 当前已建 DOM 行数（诊断用）
  var treeTotalCount = 0;                               // 模型总构件数
  var treeDeferred = false;                             // 是否启用了惰性构建

  // base64 解码为 ArrayBuffer / UTF-8 字符串（不依赖 fetch）
  function b64ToBuffer(b64) {
    var bin = atob(b64), len = bin.length, out = new Uint8Array(len);
    for (var i = 0; i < len; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }
  function b64ToText(b64) { return new TextDecoder().decode(new Uint8Array(b64ToBuffer(b64))); }

  // 用内嵌 base64 覆盖 DRACOLoader._loadLibrary，供 file:// 下免 fetch 加载解码器
  function installEmbeddedDraco(loader) {
    var bundle = window.__DRACO_B64__;
    if (!bundle) return; // bundle 未加载则保持原生 fetch
    loader._loadLibrary = function (url, responseType) {
      var b64 = bundle[url];
      if (b64 === undefined) return Promise.reject(new Error('Draco 内嵌解码器缺失：' + url));
      try {
        return Promise.resolve(responseType === 'arraybuffer' ? b64ToBuffer(b64) : b64ToText(b64));
      } catch (e) { return Promise.reject(e); }
    };
  }

  // ---- 初始化 ----
  function init() {
    installFileReaderFallback();
    var canvas = $('canvas3d');
    // v3.38.0：默认关闭对数深度缓冲（实测大模型 23→19 FPS，约 -17%，预览不能因修闪烁变卡）；
    // 闪烁主战场改在转换后处理（bin/zfight_fix.py 几何微偏移）+ 每帧动态 near/far（零 GPU 开销）。
    // 需要极限精度可手动加 ?logdepth=1 启用。
    renderer = new THREE.WebGLRenderer({ canvas: canvas, antialias: true, alpha: true,
      preserveDrawingBuffer: true,
      logarithmicDepthBuffer: /[?&]logdepth=1/.test(location.search) });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.outputEncoding = THREE.sRGBEncoding;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 0.1;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.shadowMap.autoUpdate = false;            // v3.26.0：静态模型阴影只烘焙一次，非每帧重算
    renderer.localClippingEnabled = true;             // 剖切所需

    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(50, 1, 0.01, 100000);
    camera.position.set(3, 2, 4);

    controls = new THREE.OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.screenSpacePanning = true;

    ambient = new THREE.AmbientLight(0xffffff, 0); scene.add(ambient);
    hemi = new THREE.HemisphereLight(0xffffff, 0x404552, 0); scene.add(hemi);
    dirLight = new THREE.DirectionalLight(0xffffff, 5);
    dirLight.position.set(5, 10, 7); dirLight.castShadow = true;
    dirLight.shadow.mapSize.set(2048, 2048); scene.add(dirLight); scene.add(dirLight.target);
    // v3.38.2：背光补光（不投影）——原来仅一盏 +X/+Y/+Z 主光、ambient/hemi 强度为 0，
    // 且 exposure=0.1 把 IBL 环境光压到近乎无效，朝 -Z/-X 的墙面（如 7673940）整面发黑。
    fillLight = new THREE.DirectionalLight(0xe6ecff, 1.8);
    fillLight.position.set(-5, 5, -8); fillLight.castShadow = false;
    scene.add(fillLight); scene.add(fillLight.target);

    buildEnvironment();

    gridHelper = new THREE.GridHelper(10, 20, 0x3a4250, 0x232a33); scene.add(gridHelper);
    axesHelper = new THREE.AxesHelper(2); axesHelper.visible = false; scene.add(axesHelper);

    var spGeo = new THREE.PlaneGeometry(500, 500);
    shadowPlane = new THREE.Mesh(spGeo, new THREE.ShadowMaterial({ opacity: 0.28 }));
    shadowPlane.rotation.x = -Math.PI / 2; shadowPlane.receiveShadow = true; scene.add(shadowPlane);

    // 地面接触光晕：柔和径向渐变，模拟模型落地的环境遮蔽/反光（超写实氛围）
    var gc = document.createElement('canvas'); gc.width = gc.height = 256;
    var gx = gc.getContext('2d');
    var grd = gx.createRadialGradient(128, 128, 8, 128, 128, 128);
    grd.addColorStop(0, 'rgba(90,150,230,.28)');
    grd.addColorStop(0.45, 'rgba(60,110,190,.12)');
    grd.addColorStop(1, 'rgba(0,0,0,0)');
    gx.fillStyle = grd; gx.fillRect(0, 0, 256, 256);
    groundGlow = new THREE.Mesh(
      new THREE.PlaneGeometry(1, 1),
      new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(gc), transparent: true, depthWrite: false, opacity: 0.9 })
    );
    groundGlow.rotation.x = -Math.PI / 2; groundGlow.visible = false; scene.add(groundGlow);

    clock = new THREE.Clock();
    raycaster = new THREE.Raycaster();
    mouse = new THREE.Vector2();

    gltfLoader = new THREE.GLTFLoader();
    dracoLoader = new THREE.DRACOLoader();
    dracoLoader.setDecoderPath('lib/draco/');
    // file:// 下 FileLoader 的 fetch 会被 Chrome 拦截，Draco 解码器加载挂起 → 模型"长时间解析不出来"。
    // 用内嵌 base64（draco-bundle.js）覆盖 _loadLibrary，免 fetch 直接返回解码器数据。
    installEmbeddedDraco(dracoLoader);
    gltfLoader.setDRACOLoader(dracoLoader);

    // file:// 贴图修复已下沉到 lib/GLTFLoader.js 的 GLTFParser 内部：
    // parse() 每次都会新建 parser，真正加载贴图的是 parser.textureLoader，
    // 在 GLTFLoader 实例上替换无效，故在库层对 file:// 强制改用 TextureLoader（<img>，不 fetch）。

    setBackground('dark');
    bindUI();
    bindInteraction();
    bindDragDrop();
    window.addEventListener('resize', onResize);
    onResize();
    animate();
  }

  // v3.26.0：静态阴影缓存失效通知（几何/可见性/材质/灯光变更后调一次，避免每帧重算阴影）
  function invalidateShadows() {
    if (renderer && renderer.shadowMap && renderer.shadowMap.enabled) {
      renderer.shadowMap.needsUpdate = true;
    }
  }

  // v3.26.0：性能/画质切换。大模型每帧 112 万三角×2 趟（主渲染+阴影）+ 高 DPI 2× 像素，
  // 关阴影并锁 1× 像素比通常可把 20fps 提到 50~60fps；用户可随时切回画质。
  function setPerfMode(on) {
    perfMode = !!on;
    if (renderer) renderer.setPixelRatio(perfMode ? 1 : Math.min(window.devicePixelRatio || 1, 2));
    if (dirLight) dirLight.castShadow = !perfMode;
    if (shadowPlane) shadowPlane.visible = !perfMode;
    if (currentModel) currentModel.traverse(function (o) {
      if (o.isMesh) { o.castShadow = !perfMode; o.receiveShadow = !perfMode; }
    });
    invalidateShadows();
    onResize();
    var btn = $('perfToggle');
    if (btn) {
      btn.textContent = perfMode ? '性能' : '画质';
      btn.className = perfMode ? 'perf-btn on' : 'perf-btn';
      btn.title = perfMode ? '当前：性能模式（关阴影/1×像素）· 点击切回画质'
                           : '当前：画质模式（实时阴影/高像素）· 点击切性能';
    }
  }

  function buildEnvironment() {
    // 超写实 IBL：冷暖双光渐变环境贴图（顶部天光 + 地平线 + 地面反射）
    var c = document.createElement('canvas'); c.width = 512; c.height = 256;
    var ctx = c.getContext('2d');
    var g = ctx.createLinearGradient(0, 0, 0, 256);
    g.addColorStop(0.00, '#bcd4ff');   // 天顶冷光
    g.addColorStop(0.35, '#eaf2ff');   // 上部柔光
    g.addColorStop(0.52, '#9fb4d4');   // 地平线
    g.addColorStop(0.62, '#3b4a63');   // 地面反射带
    g.addColorStop(1.00, '#141b2a');   // 地面
    ctx.fillStyle = g; ctx.fillRect(0, 0, 512, 256);
    // 两个柔和光斑，模拟摄影棚主光/补光，提升金属与玻璃反射层次
    function glow(x, y, r, color) {
      var rg = ctx.createRadialGradient(x, y, 0, x, y, r);
      rg.addColorStop(0, color); rg.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = rg; ctx.fillRect(x - r, y - r, r * 2, r * 2);
    }
    glow(150, 70, 120, 'rgba(120,190,255,.55)');
    glow(390, 90, 100, 'rgba(180,150,255,.35)');
    envTex = new THREE.CanvasTexture(c);
    envTex.mapping = THREE.EquirectangularReflectionMapping;
    var pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromEquirectangular(envTex).texture;
    pmrem.dispose();
  }

  // 渐变天空球（深空 / 浅色），比纯色背景更具空间纵深
  var skyMesh = null;
  function makeSkyTexture(top, mid, bottom) {
    var c = document.createElement('canvas'); c.width = 16; c.height = 256;
    var ctx = c.getContext('2d');
    var g = ctx.createLinearGradient(0, 0, 0, 256);
    g.addColorStop(0, top); g.addColorStop(0.55, mid); g.addColorStop(1, bottom);
    ctx.fillStyle = g; ctx.fillRect(0, 0, 16, 256);
    var t = new THREE.CanvasTexture(c);
    t.mapping = THREE.EquirectangularReflectionMapping;
    return t;
  }
  function setBackground(mode) {
    if (mode === 'transparent') { scene.background = null; renderer.setClearColor(0x000000, 0); return; }
    if (mode === 'env') { renderer.setClearColor(0x000000, 1); scene.background = envTex; return; }
    renderer.setClearColor(0x000000, 1);
    // 深空 / 浅色用渐变天空，营造 3D 空间感
    scene.background = (mode === 'light')
      ? makeSkyTexture('#dfe9ff', '#f4f7fd', '#c9d3e4')
      : makeSkyTexture('#1a2740', '#0e1626', '#050912');
  }

  // ---- 文件加载（支持外链 .gltf：把 scene.bin / 贴图内联为 data URI 后再解析）----
  // file 可以是真实 File，也可以是 zip 解压出的 { name, webkitRelativePath, _blob }（_blob 为内存 Blob）
  function blobOf(f) { return (f && f._blob) ? f._blob : f; }
  function readAsDataURL(file) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onloadend = function () { resolve(r.result); };   // 用 onloadend 以兼容 FileReader fallback shim
      r.onerror = function (e) { reject(e); };
      r.readAsDataURL(blobOf(file));
    });
  }
  function readAsAB(file) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onloadend = function () { resolve(r.result); };
      r.onerror = function (e) { reject(e); };
      r.readAsArrayBuffer(blobOf(file));
    });
  }

  function baseName(p) {
    var s = String(p || '').replace(/\\/g, '/');
    var i = s.lastIndexOf('/');
    return i >= 0 ? s.substring(i + 1) : s;
  }

  // 用本次选中的全部文件建索引：文件名 + 相对路径（两种键）都指向同一个 File
  function buildFileIndex(files) {
    var idx = {};
    for (var i = 0; i < files.length; i++) {
      var f = files[i];
      if (!f || !f.name) continue;
      idx[baseName(f.name).toLowerCase()] = f;
      if (f.webkitRelativePath) idx[f.webkitRelativePath.replace(/\\/g, '/').toLowerCase()] = f;
    }
    return idx;
  }

  function findAsset(uri, idx) {
    if (!uri || /^data:/i.test(uri)) return null;
    var key = decodeURIComponent(uri).replace(/\\/g, '/').toLowerCase();
    if (idx[key]) return idx[key];
    return idx[baseName(key)] || null;
  }

  // 把 .gltf 里外链的 buffers/images 内联为 data URI，避免任何 fetch/file 请求（file:// 也能用）
  function inlineExternalGltf(ab, idx) {
    var text = new TextDecoder().decode(new Uint8Array(ab));
    var json = JSON.parse(text);
    var missing = [];
    var jobs = [];
    (json.buffers || []).forEach(function (b) {
      if (!b.uri || /^data:/i.test(b.uri)) return;
      var f = findAsset(b.uri, idx);
      if (!f) { missing.push(b.uri); return; }
      jobs.push(readAsDataURL(f).then(function (du) { b.uri = du; }));
    });
    (json.images || []).forEach(function (im) {
      if (!im.uri || /^data:/i.test(im.uri)) return;
      var f = findAsset(im.uri, idx);
      if (!f) { missing.push(im.uri); return; }
      jobs.push(readAsDataURL(f).then(function (du) { im.uri = du; }));
    });
    return Promise.all(jobs).then(function () {
      var out = new TextEncoder().encode(JSON.stringify(json));
      return { buffer: out.buffer, missing: missing };
    });
  }

  // 用 JSZip 解压 zip，把里面的文件转成带路径的虚拟 File（_blob），再走正常加载流程
  function loadZip(zipFile) {
    if (typeof JSZip === 'undefined') { setStatus('zip 解析库未加载（lib/jszip.min.js 缺失）'); return; }
    setStatus('解压中：' + zipFile.name);
    readAsAB(zipFile).then(function (ab) {
      return JSZip.loadAsync(ab).then(function (zip) {
        var jobs = [];
        zip.forEach(function (relPath, entry) {
          if (entry.dir) return;
          jobs.push(entry.async('blob').then(function (blob) {
            return { name: baseName(relPath), webkitRelativePath: relPath, _blob: blob };
          }));
        });
        return Promise.all(jobs);
      });
    }).then(function (vfiles) {
      if (!vfiles.length) { setStatus('zip 内没有文件'); return; }
      setStatus('已解压 ' + vfiles.length + ' 个文件，正在加载模型…');
      loadFiles(vfiles);
    }).catch(function (err) {
      console.error(err);
      loadOverlayHide();
      setStatus('zip 解压失败：' + (err && err.message ? err.message : err));
    });
  }

  // files: 一次选中的多个文件（主 gltf/glb + 配套 bin/贴图），或单个 .zip
  function loadFiles(files) {
    if (!files || !files.length) return;
    var arr = [];
    for (var i = 0; i < files.length; i++) arr.push(files[i]);
    // zip：直接解压并加载其中模型
    if (arr.length === 1 && /\.zip$/i.test(arr[0].name || '')) { loadZip(arr[0]); return; }
    var idx = buildFileIndex(arr);
    var main = null;
    for (var j = 0; j < arr.length; j++) {
      if (/\.(glb|gltf)$/i.test(arr[j].name || '')) { main = arr[j]; break; }
    }
    if (!main) { setStatus('未找到 .glb / .gltf 模型文件（zip 请直接选整个压缩包）'); return; }
    loadFile(main, idx);
  }

  function loadFile(file, idx) {
    if (!file) return;
    var lower = (file.name || '').toLowerCase();
    if (!/\.(glb|gltf)$/i.test(lower)) { setStatus('仅支持 .glb / .gltf 文件'); return; }
    setStatus('读取中：' + file.name + '  (' + formatBytes(file.size) + ')');
    loadOverlayShow('正在加载模型', file.name + '  (' + formatBytes(file.size) + ')');
    loadOverlayProgress(30, '读取文件…');
    readAsAB(file).then(function (ab) {
      if (/\.gltf$/i.test(lower)) {
        return inlineExternalGltf(ab, idx || {}).then(function (res) {
          if (res.missing.length) {
            setStatus('缺少配套文件：' + res.missing.join('、') + '（请连同 .bin / 贴图一起多选，或拖入整个文件夹）');
            return;
          }
          parseModel(res.buffer, file.name, file.size);
        });
      }
      parseModel(ab, file.name, file.size);
    }).catch(function (err) {
      console.error(err);
      loadOverlayHide();
      setStatus('资源处理失败：' + (err && err.message ? err.message : err));
    });
  }

  function parseModel(buffer, fname, origBytes) {
    setStatus('解析中：' + fname);
    loadOverlayProgress(96, '解析几何…');
    gltfLoader.parse(buffer, '', function (gltf) { onModelLoaded(gltf, fname, origBytes || buffer.byteLength); },
      function (err) { console.error(err); loadOverlayHide(); setStatus('解析失败：' + (err && err.message ? err.message : err)); });
  }

  // 烘焙光照修复：很多 BIM/Blender 导出的 glTF 把"烘焙 lightmap"塞进 emissiveTexture，
  // emissiveFactor 设为灰度（如 0.3）。r128 按规范把 emissiveMap×factor 直接叠加到最终色，
  // 会把底色（尤其绿色的植物/贴图暗部）洗成灰白。这里把这类材质的 emissive 压低，恢复 baseColor 本色。
  // 判据：有 emissiveMap 且 emissive 三通道近似相等（灰度）且非纯黑 → 视为烘焙光照用途。
  function collectEmissiveFix(root) {
    emissiveOrig = [];
    if (!root) return;
    root.traverse(function (o) {
      if (!o.isMesh || !o.material) return;
      var ms = Array.isArray(o.material) ? o.material : [o.material];
      ms.forEach(function (m) {
        if (!m || !m.emissiveMap || !m.emissive) return;
        var e = m.emissive, r = e.r, g = e.g, b = e.b;
        var grayish = Math.abs(r - g) < 0.08 && Math.abs(g - b) < 0.08 && (r + g + b) > 0.05;
        if (!grayish) return;                       // 彩色自发光（如发光灯带）保留
        emissiveOrig.push({ m: m, r: r, g: g, b: b });
      });
    });
  }
  function applyEmissiveFix(on) {
    emissiveFixOn = !!on;
    for (var i = 0; i < emissiveOrig.length; i++) {
      var rec = emissiveOrig[i];
      if (emissiveFixOn) rec.m.emissive.setRGB(0, 0, 0);            // 抑制烘焙光照叠加，露出本来的 baseColor
      else rec.m.emissive.setRGB(rec.r, rec.g, rec.b);              // 还原原始 emissive
      rec.m.needsUpdate = true;
    }
    invalidateShadows();
  }

  // ---- 颜色模式 ----
  // 转换引擎在材质 extras 里同时保留了两套颜色：
  //   · material.color = baseColorFactor（引擎渲染色，线性→sRGB 后可见）
  //   · material.userData.source_graphics_rgb = [r,g,b] 0-255（Revit 原始图形色）
  // 切换只改材质 color，不改几何/属性；原始值记录在 colorOrig，随时可还原。
  // 加载构件颜色覆盖配置（还原 Revit 视图着色）
  // 支持：groupColors 按系统组批量（组成员来自 system_groups.json）+
  //       overrides 按 element_id 精确覆盖 + URL 参数最高优先。
  function getJson(url, cb) {
    try {
      var xhr = new XMLHttpRequest();
      xhr.open('GET', url, true);
      xhr.onload = function () {
        if (xhr.status === 200 || xhr.status === 0) {
          try { cb(JSON.parse(xhr.responseText)); return; } catch (e) {}
        }
        cb(null);
      };
      xhr.onerror = function () { cb(null); };
      xhr.send();
    } catch (e) { cb(null); }
  }
  function normColor(v) {
    var s = String(v).trim();
    return /^#?[0-9a-fA-F]{6}$/.test(s) ? (s[0] === '#' ? s : '#' + s) : null;
  }
  function loadColorOverridesConfig(cb) {
    // 第一层：按系统组批量着色（组→成员→颜色）
    getJson('system_groups.json', function (groupsCfg) {
      if (groupsCfg && groupsCfg.groups) {
        window.__systemGroups = groupsCfg.groups;   // 供属性面板显示组名
        getJson('color_overrides.json', function (cfg) {
          if (cfg) {
            var gc = cfg.groupColors || {};
            window.__groupColors = gc;   // 供 GLB 节点 mep_system 字段按系统名配色
            groupsCfg.groups.forEach(function (g) {
              var col = normColor(gc[g.name] || '');
              if (!col) return;
              (g.members || []).forEach(function (m) {
                colorOverrides[String(m)] = col;
              });
            });
            // 第二层：精确 element_id 覆盖（优先级高于组色）
            var ov = cfg.overrides || {};
            Object.keys(ov).forEach(function (k) {
              if (k.charAt(0) === '_') return;
              var col = normColor(ov[k]);
              if (col && /^\d+$/.test(k)) colorOverrides[k] = col;
            });
          }
          // 第三层：URL 参数最高优先
          applyUrlColors();
          if (cb) cb();
        });
      } else {
        // 没有分组文件，直接读颜色配置
        getJson('color_overrides.json', function (cfg) {
          if (cfg) {
            window.__groupColors = cfg.groupColors || {};
            var ov = cfg.overrides || {};
            Object.keys(ov).forEach(function (k) {
              if (k.charAt(0) === '_') return;
              var col = normColor(ov[k]);
              if (col && /^\d+$/.test(k)) colorOverrides[k] = col;
            });
          }
          applyUrlColors();
          if (cb) cb();
        });
      }
    });
  }
  function applyUrlColors() {
    var qp = queryParams();
    if (qp.colors) {
      qp.colors.split(',').forEach(function (pair) {
        var kv = pair.split(':');
        if (kv.length === 2 && /^\d+$/.test(kv[0].trim())) {
          var col = normColor(kv[1]);
          if (col) colorOverrides[kv[0].trim()] = col;
        }
      });
    }
  }

  function collectColorOrig(root) {
    colorOrig = [];
    clonedMats = {};
    if (!root) return;
    // 先把之前克隆过材质的 mesh 还原为原始材质（清除覆盖时需要）
    Object.keys(origMatsByMesh).forEach(function (uid) {
      var mesh = null;
      root.traverse(function (o) { if (o.uuid === uid) mesh = o; });
      if (mesh && mesh.material && origMatsByMesh[uid]) mesh.material = origMatsByMesh[uid];
    });
    origMatsByMesh = {};

    var seen = {};   // 材质去重（无覆盖时共享材质只需记录一次）
    root.traverse(function (o) {
      if (!o.isMesh || !o.material) return;
      var eid = String((o.userData && o.userData.element_id) || '');
      if (!eid && /^element_(\d+)$/.test(o.name || '')) eid = RegExp.$1;
      var mepSys = (o.userData && o.userData.mep_system) || '';
      var mepCls = (o.userData && o.userData.mep_system_classification) || '';
      var mepType = (o.userData && o.userData.mep_system_type) || '';
      // 按系统着色（v2.8.2）：优先系统分类/类型（与 GLB 烘焙同源），其次系统名。
      // 关键词按长度降序匹配，避免"排风"抢先命中"防排烟"造成同系统双色。
      var sysColor = null;
      // 已烘焙 GLB（材质名带 _sys）：颜色已写进材质，跳过二次着色，避免双色。
      var baked = false;
      var firstMat = Array.isArray(o.material) ? o.material[0] : o.material;
      if (firstMat && /_sys/.test(firstMat.name || '')) baked = true;
      if (!baked && window.__groupColors) {
        var gcs = window.__groupColors;
        var gkeys = Object.keys(gcs).filter(function (g) { return g.charAt(0) !== '_'; })
                          .sort(function (a, b) { return b.length - a.length; });
        function matchGcs(text) {
          if (!text) return null;
          if (gcs[text]) return gcs[text];
          var hit = null;
          gkeys.forEach(function (g) { if (!hit && text.indexOf(g) >= 0) hit = gcs[g]; });
          return hit;
        }
        sysColor = matchGcs(mepCls) || matchGcs(mepType) || matchGcs(mepSys);
      }
      if (sysColor && eid && !colorOverrides[eid]) colorOverrides[eid] = sysColor;
      var hasOverride = !!(eid && colorOverrides[eid]);
      var origMs = Array.isArray(o.material) ? o.material : [o.material];
      // 记录原始材质引用，便于清除覆盖时还原
      if (hasOverride) origMatsByMesh[o.uuid] = o.material;
      var newMs = origMs.map(function (m) {
        if (!m) return m;
        if (!hasOverride) return m;
        // 有覆盖色的构件：克隆材质，避免与共用同一材质的其他构件串色
        var clone = m.clone();
        clone.userData = JSON.parse(JSON.stringify(m.userData || {}));
        return clone;
      });
      if (hasOverride) {
        if (Array.isArray(o.material)) o.material = newMs;
        else o.material = newMs[0];
      }
      colorOverrideHits[eid] = hasOverride ? colorOverrides[eid] : null;
      newMs.forEach(function (m) {
        if (!m) return;
        var key = hasOverride ? ('mesh:' + o.uuid) : ('mat:' + m.uuid);
        if (seen[key]) return;
        seen[key] = true;
        var src = null;
        if (m.userData) {
          var g = m.userData.source_graphics_rgb;
          if (Array.isArray(g) && g.length >= 3) src = [g[0], g[1], g[2]];
          else if (typeof m.userData.source_color_u32 === 'number') {
            var u = m.userData.source_color_u32;
            src = [(u >> 16) & 255, (u >> 8) & 255, u & 255];
          }
        }
        colorOrig.push({ m: m, color: m.color ? m.color.clone() : null, src: src, eid: eid });
      });
    });
  }

  function applyColorMode(mode) {
    colorMode = mode || 'material';
    for (var i = 0; i < colorOrig.length; i++) {
      var rec = colorOrig[i];
      if (!rec.m || !rec.color) continue;
      // 用户显式指定的构件覆盖色优先级最高，始终生效（还原 Revit 视图着色）
      if (rec.eid && colorOverrides[rec.eid]) {
        var oc = new THREE.Color(colorOverrides[rec.eid]);
        if (oc.convertSRGBToLinear) oc.convertSRGBToLinear();
        rec.m.color.copy(oc);
        rec.m.needsUpdate = true;
        continue;
      }
      if (colorMode === 'source' && rec.src) {
        // Revit 原始图形色：0-255 sRGB → THREE.Color（setRGB 默认线性，这里用 sRGB 分量直接给）
        var r = rec.src[0] / 255, g = rec.src[1] / 255, b = rec.src[2] / 255;
        // 用 convertSRGBToLinear 让最终 sRGB 输出与 Revit 色一致
        var c = new THREE.Color(r, g, b);
        if (c.convertSRGBToLinear) c.convertSRGBToLinear();
        rec.m.color.copy(c);
      } else if (colorMode === 'neutral') {
        // 中性灰：保留明暗层次，统一降饱和
        var l = 0.299 * rec.color.r + 0.587 * rec.color.g + 0.114 * rec.color.b;
        var v = 0.35 + 0.45 * l;
        rec.m.color.setRGB(v, v, v);
      } else {
        rec.m.color.copy(rec.color);   // 还原材质渲染色
      }
      rec.m.needsUpdate = true;
    }
    invalidateShadows();
  }

  // ======== v3.38.1：共面/贴面闪烁（z-fighting）深度优先层 ========
  // 背景：Revit 导出中异材质构件会严格共面（如墙体 7708687 内表面与框架柱/混凝土梁
  // 的 +X 面平面坐标完全相等，米黄饰面/门窗也可能贴在同一平面）。共面时两面深度值
  // 数学上完全相同，float 插值舍入 + 相机变化时透明队列前到后排序漂移都会让同一像素
  // 交替胜出 → 闪烁。提高深度精度（v3.38.0 动态 near/far）无法消除「严格相等」。
  // 方案：按 Revit 类别给每个 Mesh 一个固定的微小深度前移量（polygonOffset，单位=
  // 深度缓冲最小刻度 ULP，factor=0 不做斜率偏移）。层间相差 12 ULP、同级按节点序号
  // 错开 0~11 ULP：共面时优先级高者恒胜，与相机位置/绘制顺序无关；最大偏移约
  // 107 ULP（300m 视距 ~4.6mm、50m ~0.04mm），远小于建筑构件间距，不改变正常遮挡。
  // v3.38.1：层级收紧为 0~5（层距 32 ULP；实测共面异材质翻转需 ≥24 ULP 才能稳定压住
  // float 深度插值舍入），同级按节点序号错开 0~7 ULP；最大 167 ULP。
  // 优先级：门窗/饰面/设备等贴附构件 > 机电管线 > 楼板/屋面/吊顶/基础 >
  //         结构柱/梁/桁架 > 墙 > 其他默认。
  var DEPTH_RANK_RULES = [
    // 5：贴附/表皮/室内外成品构件（共面时应盖住宿主墙、楼板、结构）
    [5, /^(windows?|doors?|curtain|generic models?|wall sweeps?|railings?|stairs?|ramps?|casework|furniture|lighting|electrical|plumbing|mechanical|communication|data devices?|fire alarm|security devices?|specialty|entourage|site|parking|signage|skylights?|top rails?|handrails?)/i],
    // 4：机电管线（穿墙/穿板/安装面应可见）
    [4, /(duct|pipe|fittings?|cable tray|cabletray|conduit|wire|sprinkler|insulation|piping|hvac|diffuser|terminals?)/i],
    // 3：楼板/屋面/吊顶/基础（水平面层优先于其下结构）
    [3, /^(floors?|roofs?|ceilings?|structural foundations?|slabs?|floor slab)/i],
    // 2：结构柱/梁/桁架/钢筋/连接（与砌体墙共面时混凝土/钢结构露出）
    [2, /^(structural columns?|columns?|structural framing|beams?|girders?|trusses?|rebar|stiffeners?|structural (area|path|fabric)|beam systems?|structural connection)/i],
    // 1：墙（建筑墙/砌体墙，作为宿主垫底）
    [1, /^(walls?|wall|partitions?)/i]
  ];
  var DEPTH_RANK_STEP = 32;
  var DEPTH_TIE_SLOTS = 8;
  function depthRankOf(o) {
    var rp = realProps(o);
    var cat = String(rp['类别'] || rp['Category'] || (o.userData && o.userData.Category) || '');
    if (!cat) cat = detectFamilyCategory(o);
    for (var i = 0; i < DEPTH_RANK_RULES.length; i++) {
      if (DEPTH_RANK_RULES[i][1].test(cat)) return DEPTH_RANK_RULES[i][0];
    }
    return 0;
  }
  function applyCoplanarDepthPriority(root) {
    if (!root || /[?&]nobias=1/.test(location.search)) return;
    var cache = {};
    var seq = 0;
    root.traverse(function (o) {
      if (!o.isMesh || !o.material) return;
      var idx = seq++;
      // 同一 Mesh 的材质数组共用同一偏移（与其它 Mesh 按 原材质+偏移 复用克隆）
      var units = -(depthRankOf(o) * DEPTH_RANK_STEP + (idx % DEPTH_TIE_SLOTS));
      o.userData = o.userData || {};
      o.userData.depthBiasUnits = units;
      var mapMat = function (m) {
        if (!m) return m;
        var key = m.uuid + '|' + units;
        var c = cache[key];
        if (!c) {
          c = m.clone();
          c.polygonOffset = true;
          c.polygonOffsetFactor = 0;
          c.polygonOffsetUnits = units;
          // 记录来源，便于诊断与清理
          c.userData = c.userData || {};
          c.userData.depthBiasUnits = units;
          cache[key] = c;
        }
        return c;
      };
      if (Array.isArray(o.material)) o.material = o.material.map(mapMat);
      else o.material = mapMat(o.material);
    });
  }

  function onModelLoaded(gltf, fname, byteLength) {
    loadOverlayHide();   // v3.6.2：模型就绪，撤掉虚化遮罩
    // v3.30.5：仅无 BIM_GO 作者标记的早期 GLB 才启用前端历史单位换算
    try {
      var _asset = gltf.parser && gltf.parser.json && gltf.parser.json.asset;
      window.__bimLegacyUnits = !(_asset && _asset.extras && _asset.extras.author);
    } catch (e) { window.__bimLegacyUnits = false; }
    clearModel();
    currentModel = gltf.scene || (gltf.scenes && gltf.scenes[0]);
    // 多 primitive 节点：GLTFLoader 拆成多个 Mesh，只有第一个带 extras（BIM 属性）。
    // 把父节点（Group）的 userData 继承给每个子 Mesh，使 mesh_635_1..N 也有属性（v3.5.9）。
    currentModel.traverse(function (o) {
      if (o.isMesh) {
        o.castShadow = true; o.receiveShadow = true;
        if (!(o.userData && o.userData.element_id) && o.parent && o.parent.userData && o.parent.userData.element_id) {
          if (!o.userData) o.userData = {};
          ['element_id', 'revit_properties', 'revit_properties_zh', 'revit_properties_grouped',
           'mep_system', 'mep_system_type', 'mep_system_classification'].forEach(function (k) {
            if (o.userData[k] === undefined && o.parent.userData[k] !== undefined) {
              o.userData[k] = o.parent.userData[k];
            }
          });
        }
      }
    });
    applyCoplanarDepthPriority(currentModel);   // v3.38.1：共面深度优先层（先于材质颜色采集，使克隆材质同步进入 colorOrig）
    collectEmissiveFix(currentModel);
    applyEmissiveFix(emissiveFixOn);
    collectColorOrig(currentModel);
    applyColorMode(colorMode);
    // 诊断：报告颜色覆盖命中（还原 Revit 视图着色）
    var hitKeys = Object.keys(colorOverrideHits).filter(function (k) { return colorOverrideHits[k]; });
    if (hitKeys.length) {
      var summary = hitKeys.map(function (k) { return k + '=' + colorOverrideHits[k]; }).join(', ');
      console.log('[BIM_GO] 颜色覆盖命中', hitKeys.length, '个构件：', summary);
      document.body.setAttribute('data-color-overrides', hitKeys.length + ':' + summary);
      // 状态栏显示批量覆盖命中数（用户可见，也便于验证）
      if ($('status')) {
        var prev = $('status').textContent || '';
        if (prev.indexOf('系统着色') < 0) {
          $('status').textContent = '系统着色 ' + hitKeys.length + ' 个构件 · ' + prev;
        }
      }
    }
    scene.add(currentModel);
    $('emptyHint').style.display = 'none';
    frameModel();
    fixQuantizedPositions(currentModel);
    // v3.26.0：超过 60 万三角的模型自动启用性能模式，保证大模型流畅交互
    var _triCount = 0;
    currentModel.traverse(function (o) {
      if (o.isMesh && o.geometry) {
        var _g = o.geometry;
        _triCount += _g.index ? _g.index.count / 3
          : (_g.attributes.position ? _g.attributes.position.count / 3 : 0);
      }
    });
    setPerfMode(_triCount > 600000);
    // v3.39.4：按模型类型自动选中合适的页签——Revit 模型默认「项目浏览器」，
    // 无 Revit 属性的通用 GLB 默认「默认分类」（若用户原先在专业/系统/楼层则保留）。
    var _bim = modelHasBimProps();
    if (_bim && currentTreeMode === 'default') currentTreeMode = 'family';
    else if (!_bim && currentTreeMode === 'family') currentTreeMode = 'default';
    syncDimModeButtons(currentTreeMode);
    buildComponentTree(currentModel, currentTreeMode);
    setupAnimations(gltf.animations || []);
    setupSkeleton(currentModel);
    showStats(currentModel, gltf.animations || [], byteLength, fname);
    // ?sel=element_id：按构件 ID 自动选中并聚焦（便于按 ID 核对属性）
    try {
      var _sel = (location.search.match(/[?&]sel=(\d+)/) || [])[1];
      if (_sel) {
        var _target = null;
        currentModel.traverse(function (o) {
          if (!_target && String((o.userData && o.userData.element_id) || '') === _sel) _target = o;
        });
        if (_target) { selectObject(_target); frameModel(); }
      }
    } catch (e) {}
    $('fileName').textContent = fname;
    // 嵌入工作台时把文件名回传给父页面顶栏显示
    try { if (window.parent !== window) window.parent.postMessage({ type: 'BIM_GO_FILENAME', file: fname }, '*'); } catch (e) {}
    // 导出面板：记录原始大小与动画，预填文件名
    currentClips = gltf.animations || [];
    lastLoadedBytes = byteLength;
    $('expOriginal').textContent = formatBytes(byteLength);
    $('expResult').textContent = '';
    $('expName').value = (fname.replace(/\.(glb|gltf)$/i, '') || 'model') + '_compressed';
    setStatus('已加载：' + fname);
  }

  function frameModel() {
    var box = new THREE.Box3().setFromObject(currentModel);
    if (box.isEmpty()) return;
    bounds = box.clone();
    var size = box.getSize(new THREE.Vector3());
    var center = box.getCenter(new THREE.Vector3());
    modelMaxDim = Math.max(size.x, size.y, size.z) || 1;
    _sceneRadius = (size.length() / 2) * 1.25 || modelMaxDim;

    currentModel.position.sub(center);
    // v3.38.1：模型居中后的包围盒（同步DepthRange 用真实 AABB 求相机到模型的距离）
    _sceneBox = box.clone().translate(center.clone().negate());
    controls.target.set(0, 0, 0);

    var fov = camera.fov * Math.PI / 180;
    var dist = (modelMaxDim / 2) / Math.tan(fov / 2) * 1.7;
    camera.position.set(dist * 0.7, dist * 0.55, dist);
    camera.near = Math.max(modelMaxDim / 1000, 0.001);
    camera.far = modelMaxDim * 200;
    camera.updateProjectionMatrix();
    controls.update();

    shadowPlane.position.y = -modelMaxDim / 2 - 0.002;
    var d = modelMaxDim * 1.3;
    dirLight.shadow.camera.left = -d; dirLight.shadow.camera.right = d;
    dirLight.shadow.camera.top = d; dirLight.shadow.camera.bottom = -d;
    dirLight.shadow.camera.near = modelMaxDim * 0.005; dirLight.shadow.camera.far = modelMaxDim * 12;
    dirLight.shadow.camera.bias = -0.0006; dirLight.shadow.camera.updateProjectionMatrix();
    dirLight.position.set(d, d * 1.6, d * 0.8);
    dirLight.target.position.set(0, 0, 0); dirLight.target.updateMatrixWorld();
    // v3.38.2：补光固定放在主光的背侧（-X/-Z 上方），照亮背光面；不投影、不随性能模式变化
    if (fillLight) {
      fillLight.position.set(-d * 0.6, d * 0.55, -d * 0.9);
      fillLight.target.position.set(0, 0, 0); fillLight.target.updateMatrixWorld();
    }
    gridHelper.scale.setScalar(Math.max(1, modelMaxDim / 10));
    if (groundGlow) {
      groundGlow.position.y = -modelMaxDim / 2 - 0.004;
      groundGlow.scale.setScalar(modelMaxDim * 1.6);
      groundGlow.visible = gridHelper.visible;
    }

    buildExplodeTargets();
    resetClipUI();
    if (bboxHelper) updateBBox();
    invalidateShadows();
  }

  function frameObject(box) {
    if (!box || box.isEmpty()) return;
    var size = box.getSize(new THREE.Vector3());
    var center = box.getCenter(new THREE.Vector3());
    var maxDim = Math.max(size.x, size.y, size.z) || 1;
    var fov = camera.fov * Math.PI / 180;
    var dist = (maxDim / 2) / Math.tan(fov / 2) * 1.8;
    var dir = camera.position.clone().sub(controls.target).normalize();
    controls.target.copy(center);
    camera.position.copy(center).addScaledVector(dir, dist);
    camera.near = Math.max(maxDim / 1000, 0.001);
    camera.far = maxDim * 200;
    camera.updateProjectionMatrix();
    controls.update();
  }

  function setupAnimations(clips) {
    mixer = null; actions = []; currentAction = null; isPlaying = false;
    var panel = $('animPanel');
    if (!clips || clips.length === 0) { panel.style.display = 'none'; $('animSelect').innerHTML = ''; return; }
    panel.style.display = '';
    mixer = new THREE.AnimationMixer(currentModel);
    var sel = $('animSelect'); sel.innerHTML = '';
    clips.forEach(function (clip, i) {
      var opt = document.createElement('option'); opt.value = String(i); opt.textContent = clip.name || ('动画 ' + (i + 1));
      sel.appendChild(opt); actions.push(mixer.clipAction(clip));
    });
    playClip(0);
  }

  function playClip(i) {
    if (!mixer || !actions[i]) return;
    if (currentAction) currentAction.stop();
    currentAction = actions[i];
    currentAction.reset();
    currentAction.timeScale = parseFloat($('animSpeed').value);
    currentAction.play();
    isPlaying = true; $('playToggle').textContent = '⏸ 暂停';
  }

  function setupSkeleton(root) {
    if (skeletonHelper) { scene.remove(skeletonHelper); skeletonHelper = null; }
    var hasSkin = false; root.traverse(function (o) { if (o.isSkinnedMesh) hasSkin = true; });
    $('skeletonToggle').disabled = !hasSkin; $('skeletonToggle').checked = false;
    if (hasSkin) {
      skeletonHelper = new THREE.SkeletonHelper(root);
      skeletonHelper.material.linewidth = 2; skeletonHelper.visible = false; scene.add(skeletonHelper);
    }
  }

  function updateBBox() {
    if (bboxHelper) { scene.remove(bboxHelper); bboxHelper.geometry.dispose(); bboxHelper = null; }
    if (!$('bboxToggle').checked) return;
    var box = new THREE.Box3().setFromObject(currentModel);
    if (box.isEmpty()) return;
    bboxHelper = new THREE.Box3Helper(box, 0x4f9dff); scene.add(bboxHelper);
  }

  // ===== 仪表台：实时帧率折线（v3.5.2）=====
  var fpsHistory = [], fpsTick = 0, lowFpsStreak = 0;
  function updateFpsChart() {
    var line = $('fpsLine'), area = $('fpsArea');
    if (!line || !area || !fpsHistory.length) return;
    var W = 260, H = 54, n = fpsHistory.length;
    var pts = fpsHistory.map(function (v, i) {
      var x = (i / Math.max(1, n - 1)) * W;
      var y = H - (Math.min(120, v) / 120) * H;
      return x.toFixed(1) + ',' + y.toFixed(1);
    });
    line.setAttribute('d', 'M' + pts.join(' L'));
    area.setAttribute('d', 'M0,' + H + ' L' + pts.join(' L') + ' L' + W + ',' + H + ' Z');
    var last = fpsHistory[n - 1];
    var fv = $('fpsVal'), mv = $('frameVal');
    if (fv) fv.textContent = Math.round(last);
    if (mv) mv.textContent = (1000 / Math.max(1, last)).toFixed(1);
  }

  function showStats(root, clips, byteLength, fname) {
    var meshes = 0, tris = 0, verts = 0, mats = {}, texs = {}, skinned = 0, bones = 0;
    root.traverse(function (o) {
      if (o.isMesh) {
        meshes++;
        var g = o.geometry;
        if (g) {
          if (g.index) tris += g.index.count / 3;
          else if (g.attributes && g.attributes.position) tris += g.attributes.position.count / 3;
          if (g.attributes && g.attributes.position) verts += g.attributes.position.count;
        }
        var m = Array.isArray(o.material) ? o.material : [o.material];
        m.forEach(function (mm) {
          if (mm) {
            mats[mm.uuid] = true;
            ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'aoMap', 'emissiveMap', 'alphaMap'].forEach(function (k) { if (mm[k]) texs[mm[k].uuid] = true; });
          }
        });
      }
      if (o.isSkinnedMesh) skinned++;
      if (o.isBone) bones++;
    });
    // v3.22.0：集合统计并入底部「几何统计」区域，所有维度去重、各出现一次
    function setTxt(id, v) { var el = $(id); if (el) el.textContent = v; }
    var elems = 0;
    root.traverse(function (o) {
      if ((o.userData && o.userData.element_id) || (o.userData && o.userData.extras && o.userData.extras.element_id)) elems++;
    });
    setTxt('insState', '就绪 · WEBGL');
    setTxt('insVerts', Math.round(verts).toLocaleString());
    setTxt('insTris', Math.round(tris).toLocaleString());
    setTxt('insObjs', meshes.toLocaleString());
    setTxt('insElems', elems.toLocaleString());
    setTxt('insSize', formatBytes(byteLength));
    setTxt('insMats', String(Object.keys(mats).length));
    setTxt('insTexs', String(Object.keys(texs).length));
    setTxt('insAnims', String(clips.length));
  }

  // ======== 构件筛选树 ========
  function nodeLabel(o, i) {
    if (o.name) return o.name;
    if (o.isMesh) return '网格 ' + i;
    if (o.isBone) return '骨骼 ' + i;
    if (o.isGroup) return '组 ' + i;
    return '节点 ' + i;
  }

  // ======== v3.39.2：通用 GLB 组件层级（无 Revit element_id 的模型）========
  // 模型形如 scene → 单一包装根(Group) → 组件组(Group，如 003-monitor-24-inch) → 零件 Mesh。
  // 旧逻辑项目浏览器只收集 leaf Mesh、拾取也只返回 leaf Mesh，导致一台显示器被拆成
  // 4 个零件、无法按「整台显示器」选中。这里统一：
  //   hierarchyContainer()：从 currentModel 沿「唯一子 Group」下钻到实际组件容器；
  //   hierarchyRoots()：容器下的直属子节点（每个即一个可独立选中的组件）；
  //   pickComponentOf(mesh)：把命中的零件 Mesh 归并回其所属组件根（有 element_id 的 BIM 模型直接返回自身）。
  // v3.39.5：修复 KHR_mesh_quantization 量化顶点导致的拾取失灵。
  // 量化模型 POSITION 为 normalized 的 Int16/Uint16/Int8/Uint8：GPU 渲染自动归一化（显示正常），
  // 但 Three r128 的 BufferAttribute.getX/Y/Z 直接返回原始整数（如 31787），使 Raycaster 求交的
  // 三角形飘到成千上万单位之外，薄小构件（键盘/鼠标等）点不中，反而被假三角形遮挡或误选。
  // 这里在 frameModel 之后把 position 反归一化为非 normalized 的 Float32（与 GPU 实际渲染坐标完全一致）。
  function _denormQ(v, arr) {
    if (arr instanceof Int8Array) return Math.max(v / 127, -1);
    if (arr instanceof Int16Array) return Math.max(v / 32767, -1);
    if (arr instanceof Uint8Array) return v / 255;
    if (arr instanceof Uint16Array) return v / 65535;
    return v;
  }
  function fixQuantizedPositions(root) {
    if (!root || !root.traverse) return 0;
    var fixed = 0;
    root.traverse(function (o) {
      if (!o.isMesh || !o.geometry) return;
      var g = o.geometry;
      var pos = g.attributes && g.attributes.position;
      if (!pos || !pos.normalized || !pos.array || typeof pos.array[0] !== 'number') return;
      var it = pos.itemSize, cnt = pos.count;
      var f = new Float32Array(cnt * it);
      if (pos.isInterleavedBufferAttribute) {
        var ib = pos.data || {};
        var st = ib.stride || pos.stride || it;
        var baseArr = ib.array || pos.array;
        for (var i = 0; i < cnt; i++) {
          for (var k = 0; k < it; k++) {
            f[i * it + k] = _denormQ(baseArr[pos.offset + i * st + k], baseArr);
          }
        }
      } else {
        for (var j = 0; j < f.length; j++) f[j] = _denormQ(pos.array[j], pos.array);
      }
      g.setAttribute('position', new THREE.BufferAttribute(f, it, false));
      g.boundingBox = null;
      g.boundingSphere = null;
      g.computeBoundingBox();
      g.computeBoundingSphere();
      fixed++;
    });
    return fixed;
  }
  function modelHasBimProps() {
    var has = false;
    if (currentModel) currentModel.traverse(function (o) {
      if (has || !o.isMesh || !o.userData) return;
      if (o.userData.element_id || o.userData.revit_properties || o.userData.revit_properties_zh) has = true;
    });
    return has;
  }
  function hierarchyContainer() {
    var r = currentModel;
    while (r && r.children && r.children.length === 1) {
      var c = r.children[0];
      if (c && !c.isMesh && !c.isSprite && c.children && c.children.length) { r = c; continue; }
      break;
    }
    return r || null;
  }
  function hierarchyRoots() {
    var r = hierarchyContainer();
    if (!r) return [];
    if (r.isMesh) return [r];
    return (r.children || []).slice();
  }
  function pickComponentOf(obj) {
    if (!obj || !currentModel) return obj;
    var r = hierarchyContainer();
    if (!r || r.isMesh || obj === r) return obj;
    var node = obj;
    while (node && node.parent && node.parent !== r && node.parent !== currentModel) node = node.parent;
    if (node && node.parent === r) return node;
    return obj;
  }
  // v3.39.3：通用 GLB 默认分类——无 Revit 类别时按组件名称归入中文默认分类；
  // 规则未命中统一进入「默认分类」，保证任何通用 GLB 都有可浏览的分类层级。
  var GENERIC_CAT_RULES = [
    ['隔断屏风', /acoustic[-_ ]?screen|screen[-_ ]?floor|divider|partition|cable[-_ ]?spine|privacy|acoustic[-_ ]?panel/],
    ['电脑与显示设备', /monitor|display|screen|\bkeyboard\b|keyboard|mouse|webcam|laptop|computer|speaker|headset|dock/],
    ['办公设备', /printer|scanner|copier|projector|shredder|phone[-_ ]?booth|telephone|phone/],
    ['照明灯具', /task[-_ ]?light|\blight\b|\blamp\b|chandelier|sconce|lighting/],
    ['绿植景观', /planter|\bplant\b|\btree\b|flower|landscape|greenery/],
    ['办公家具', /bench[-_ ]?desk|bench|desk(?![-_ ]?mounted)|table|chair|stool|ottoman|sofa|seat|cabinet|pedestal|drawer|locker|shelf|bookcase|wardrobe|stand/],
    ['生活用品', /\bmug\b|bottle|cup\b|coaster|name[-_ ]?plate|signage|waste|\bbin\b|recycling|basket|umbrella|tray/]
  ];
  var GENERIC_CAT_FALLBACK = '默认分类';
  var treeGenericMode = false;
  function genericCategoryOf(o) {
    var s = String((o && o.name) || '').toLowerCase();
    if (!s && o && o.traverse) o.traverse(function (d) { if (!s && d.name) s = String(d.name).toLowerCase(); });
    for (var i = 0; i < GENERIC_CAT_RULES.length; i++) {
      if (GENERIC_CAT_RULES[i][1].test(s)) return GENERIC_CAT_RULES[i][0];
    }
    return GENERIC_CAT_FALLBACK;
  }

  function buildComponentTree(root, mode) {
    mode = mode || currentTreeMode || 'tree';
    currentTreeMode = mode;
    var container = $('treeBody');
    container.innerHTML = '';
    treeNodes = {};
    groupRows = {};
    lazyBuilders = {};        // 清除上一轮残留的惰性构建器
    treeItemCount = 0;
    treeTotalCount = 0;
    searchQuery = '';
    if ($('treeSearch')) $('treeSearch').value = '';
    var hint = $('treeHint'); if (hint) hint.style.display = 'none';
    var idc = 0;

    // 单节点行（真实 3D 节点）。惰性建行（v2.9）：只建当前行，
    // 子节点 DOM 延迟到首次展开时才建——上万构件不再一次性建数万 DOM。
    function buildNode(obj, parentEl, labelOverride) {
      var id = 'tn' + (idc++);
      obj.userData.treeId = id;
      if (obj.userData.cbxVisible === undefined) obj.userData.cbxVisible = (obj.visible !== false);
      treeNodes[id] = obj;
      var item = document.createElement('div'); item.className = 'tree-item';
      var row = document.createElement('div'); row.className = 'tree-row'; row.dataset.id = id;
      var hasKids = obj.children && obj.children.length > 0;
      var twirl = document.createElement('span');
      twirl.className = 'twirl' + (hasKids ? '' : ' leaf');
      twirl.textContent = hasKids ? '▸' : '•';   // 默认收起
      var cbx = document.createElement('input'); cbx.type = 'checkbox'; cbx.className = 'cbx';
      cbx.checked = (obj.userData.cbxVisible !== false);
      cbx.addEventListener('change', function () {
        obj.userData.cbxVisible = cbx.checked;
        // 通用 GLB 组件组勾选：同步到组内零件，保证取消/恢复后状态一致
        if (obj.userData && obj.userData.componentRoot) obj.traverse(function (d) { if (d.isMesh) d.userData.cbxVisible = cbx.checked; });
        applyVisibility(); refreshTreeChecks();
      });
      cbx.addEventListener('click', function (e) { e.stopPropagation(); });
      var lbl = document.createElement('span'); lbl.className = 'lbl'; lbl.textContent = labelOverride || nodeLabel(obj, idc);
      lbl.title = (obj.name || '') + '  [' + obj.type + ']';
      lbl.addEventListener('click', function (e) {
        e.stopPropagation();
        selectObject(obj);
        var b = new THREE.Box3().setFromObject(obj); frameObject(b);
      });
      var expBtn = document.createElement('button'); expBtn.className = 'exp-btn'; expBtn.textContent = '⤓';
      expBtn.title = '导出该层级（含子构件）为 GLB'; expBtn.dataset.id = id;
      row.appendChild(twirl); row.appendChild(cbx); row.appendChild(lbl); row.appendChild(expBtn);
      item.appendChild(row);
      if (hasKids) {
        var kids = document.createElement('div'); kids.className = 'tree-children collapsed';
        item.appendChild(kids);
        var key = nextLazyKey();
        kids.dataset.lazy = key;
        lazyBuilders[key] = function () {
          var frag = document.createDocumentFragment();
          obj.children.forEach(function (ch) { buildNode(ch, frag); });
          kids.appendChild(frag);
        };
        twirl.addEventListener('click', function (e) {
          e.stopPropagation();
          if (kids.classList.contains('collapsed')) {
            ensureChildren(kids);
            kids.classList.remove('collapsed');
            twirl.textContent = '▾';
          } else {
            kids.classList.add('collapsed');
            twirl.textContent = '▸';
          }
        });
      }
      parentEl.appendChild(item);
      treeItemCount++;
    }

    // 分组模式的一级目录（合成行，不对应真实 3D 节点；勾选联动其下全部构件）
    function buildGroup(title, groupKey, meshes, parentEl) {
      var item = document.createElement('div'); item.className = 'tree-item group-item';
      var row = document.createElement('div'); row.className = 'tree-row group-row'; row.dataset.synthetic = '1'; row.dataset.group = groupKey;
      var twirl = document.createElement('span'); twirl.className = 'twirl'; twirl.textContent = '▾';
      var cbx = document.createElement('input'); cbx.type = 'checkbox'; cbx.className = 'cbx group-cbx'; cbx.checked = true;
      cbx.addEventListener('click', function (e) { e.stopPropagation(); });
      var lbl = document.createElement('span'); lbl.className = 'lbl'; lbl.textContent = title + ' (' + meshes.length + ')';
      // 数据来源标注：组内若全部来自真实 Revit 属性则加标记（v2.5）
      var srcReal = meshes.length > 0 && meshes.every(function (m) {
        var ds = (m.userData || {}).dimSource || {};
        return ds[mode] === 'revit' || (mode === 'system' && ds.system === 'revit');
      });
      if (srcReal) { lbl.textContent += ' ✓'; lbl.title = title + ' · 数据来源：Revit 真实属性'; }
      var expBtn = document.createElement('button'); expBtn.className = 'exp-btn'; expBtn.textContent = '⤓';
      expBtn.title = '导出该目录下全部构件为 GLB（保留世界位置）'; expBtn.dataset.group = groupKey;
      groupRows[groupKey] = { meshes: meshes, name: title };
      var kids = document.createElement('div'); kids.className = 'tree-children collapsed';
      row.appendChild(twirl); row.appendChild(cbx); row.appendChild(lbl); row.appendChild(expBtn);
      item.appendChild(row); item.appendChild(kids);
      twirl.textContent = '▸';   // 默认收起
      var gkey = nextLazyKey();
      lazyBuilders[gkey] = function () {
        var frag = document.createDocumentFragment();
        meshes.forEach(function (m) { buildNode(m, frag); });
        kids.appendChild(frag);
      };
      kids.dataset.lazy = gkey;
      twirl.addEventListener('click', function (e) {
        e.stopPropagation();
        if (kids.classList.contains('collapsed')) {
          ensureChildren(kids);
          kids.classList.remove('collapsed');
          twirl.textContent = '▾';
        } else {
          kids.classList.add('collapsed');
          twirl.textContent = '▸';
        }
      });
      // 勾选直接作用于全部 meshes（不依赖子节点是否已建 DOM）
      cbx.addEventListener('change', function () {
        meshes.forEach(function (m) { m.userData.cbxVisible = cbx.checked; });
        kids.querySelectorAll('.tree-row[data-id] .cbx').forEach(function (c) { c.checked = cbx.checked; });
        applyVisibility();
        refreshTreeChecks();
      });
      cbx.checked = meshes.every(function (m) { return m.userData.cbxVisible !== false; });
      parentEl.appendChild(item);
      return { item: item, kids: kids, row: row };
    }

    // 项目浏览器：Revit 风格三级目录（族类别 → 族 → 类型），合成分组行支持任意层级嵌套
    function buildFamilyGroup(title, groupKey, data, parentEl, level) {
      var item = document.createElement('div'); item.className = 'tree-item group-item family-item';
      item.dataset.familyLevel = level;
      var row = document.createElement('div'); row.className = 'tree-row group-row'; row.dataset.synthetic = '1'; row.dataset.group = groupKey;
      var twirl = document.createElement('span'); twirl.className = 'twirl'; twirl.textContent = '▾';
      var cbx = document.createElement('input'); cbx.type = 'checkbox'; cbx.className = 'cbx group-cbx'; cbx.checked = true;
      cbx.addEventListener('click', function (e) { e.stopPropagation(); });
      var lbl = document.createElement('span'); lbl.className = 'lbl';
      lbl.textContent = (level === 1 ? '▣ ' : '▤ ') + title + ' (' + familyLeafCount(data) + ')';
      lbl.title = (level === 1 ? '族类别：' : '族：') + title;
      var expBtn = document.createElement('button'); expBtn.className = 'exp-btn'; expBtn.textContent = '⤓';
      expBtn.title = '导出该' + (level === 1 ? '类别' : '族') + '下全部构件为 GLB（保留世界位置）'; expBtn.dataset.group = groupKey;
      groupRows[groupKey] = { meshes: familyAllMeshes(data), name: title };
      var kids = document.createElement('div'); kids.className = 'tree-children collapsed';
      row.appendChild(twirl); row.appendChild(cbx); row.appendChild(lbl); row.appendChild(expBtn);
      item.appendChild(row); item.appendChild(kids);
      twirl.textContent = '▸';   // 默认收起
      var fkey = nextLazyKey();
      lazyBuilders[fkey] = function () {
        var frag = document.createDocumentFragment();
        if (level === 1) {
          Object.keys(data).sort(function (a, b) { return a.localeCompare(b, 'zh-CN'); }).forEach(function (fam) {
            buildFamilyGroup(fam, groupKey + '|' + fam, data[fam], frag, 2);
          });
        } else {
          data.forEach(function (m) {
            var rp = realProps(m);
            var shown = rp['类型名称'] || rp['Type Name'] || stripLeadingNumber(m.name || '');
            buildNode(m, frag, shown || undefined);
          });
        }
        kids.appendChild(frag);
      };
      kids.dataset.lazy = fkey;
      twirl.addEventListener('click', function (e) {
        e.stopPropagation();
        if (kids.classList.contains('collapsed')) {
          ensureChildren(kids);
          kids.classList.remove('collapsed');
          twirl.textContent = '▾';
        } else {
          kids.classList.add('collapsed');
          twirl.textContent = '▸';
        }
      });
      // 勾选作用于全部叶子 meshes（数据驱动，不依赖 DOM 是否已建）
      var allMeshes = familyAllMeshes(data);
      cbx.addEventListener('change', function () {
        allMeshes.forEach(function (m) { m.userData.cbxVisible = cbx.checked; });
        kids.querySelectorAll('.tree-row[data-id] .cbx').forEach(function (c) { c.checked = cbx.checked; });
        applyVisibility();
        refreshTreeChecks();
      });
      cbx.checked = allMeshes.length > 0 && allMeshes.every(function (m) { return m.userData.cbxVisible !== false; });
      parentEl.appendChild(item);
    }

    // v3.39.3：通用 GLB 默认分类目录（合成行，下辖整件组件 buildNode；仅用于「默认分类」页签）
    function buildFamilyTreeInto(container) {
      // 项目浏览器：从构件名/祖先名推断族类别与族名，形成 类别 → 族 → 类型 三级
      var catMap = {};
      if (currentModel) currentModel.traverse(function (o) {
        if (!o.isMesh) return;
        var cat = detectFamilyCategory(o);
        // 族名优先用真实「类型名称」（v2.5），缺失才回退名称推断
        var rp = realProps(o);
        var fam = rp['类型名称'] || rp['Type Name'] || extractFamilyName(o.name || '');
        if (!catMap[cat]) catMap[cat] = {};
        if (!catMap[cat][fam]) catMap[cat][fam] = [];
        catMap[cat][fam].push(o);
      });
      var cats = Object.keys(catMap).sort(function (a, b) {
        if (a === '其他') return 1;
        if (b === '其他') return -1;
        return a.localeCompare(b, 'zh-CN');
      });
      if (!cats.length) container.innerHTML = '<div class="tree-empty">未识别到可分组构件</div>';
      else cats.forEach(function (c) { buildFamilyGroup(c, 'family:' + c, catMap[c], container, 1); });
    }
    function buildGenericDefaultTreeInto(container) {
      if (currentModel) currentModel.traverse(function (o) {
        if (o.userData && o.userData.componentRoot) delete o.userData.componentRoot;
      });
      var hRoots = hierarchyRoots();
      if (!hRoots.length) { container.innerHTML = '<div class="tree-empty">未识别到可分组构件</div>'; return; }
      // v3.39.3：按默认分类归组（规则表顺序 + 默认分类兜底），分类下仍按整件组件展示
      var gcatMap = {};
      hRoots.forEach(function (r) {
        if (r.userData) r.userData.componentRoot = true;
        var gc = genericCategoryOf(r);
        if (!gcatMap[gc]) gcatMap[gc] = [];
        gcatMap[gc].push(r);
      });
      var gcats = Object.keys(gcatMap).sort(function (a, b) {
        if (a === GENERIC_CAT_FALLBACK) return 1;
        if (b === GENERIC_CAT_FALLBACK) return -1;
        var ia = GENERIC_CAT_RULES.findIndex(function (x) { return x[0] === a; });
        var ib = GENERIC_CAT_RULES.findIndex(function (x) { return x[0] === b; });
        return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
      });
      gcats.forEach(function (gc) { buildGenericCategoryGroup(gc, 'gcat:' + gc, gcatMap[gc], container); });
    }
    function buildGenericCategoryGroup(title, groupKey, comps, parentEl) {
      var item = document.createElement('div'); item.className = 'tree-item group-item';
      var row = document.createElement('div'); row.className = 'tree-row group-row'; row.dataset.synthetic = '1'; row.dataset.group = groupKey;
      var twirl = document.createElement('span'); twirl.className = 'twirl'; twirl.textContent = '▸';
      var cbx = document.createElement('input'); cbx.type = 'checkbox'; cbx.className = 'cbx group-cbx';
      var lbl = document.createElement('span'); lbl.className = 'lbl';
      lbl.textContent = '▣ ' + title + ' (' + comps.length + ')';
      lbl.title = '默认分类：' + title + ' · ' + comps.length + ' 个组件';
      var expBtn = document.createElement('button'); expBtn.className = 'exp-btn'; expBtn.textContent = '⤓';
      expBtn.title = '导出该分类下全部构件为 GLB（保留世界位置）'; expBtn.dataset.group = groupKey;
      var allMeshes = [];
      comps.forEach(function (c) { c.traverse(function (d) { if (d.isMesh) allMeshes.push(d); }); });
      groupRows[groupKey] = { meshes: allMeshes, name: title };
      var kids = document.createElement('div'); kids.className = 'tree-children collapsed';
      row.appendChild(twirl); row.appendChild(cbx); row.appendChild(lbl); row.appendChild(expBtn);
      item.appendChild(row); item.appendChild(kids);
      var gkey = nextLazyKey();
      lazyBuilders[gkey] = function () {
        var frag = document.createDocumentFragment();
        comps.forEach(function (c) { buildNode(c, frag); });
        kids.appendChild(frag);
      };
      kids.dataset.lazy = gkey;
      twirl.addEventListener('click', function (e) {
        e.stopPropagation();
        if (kids.classList.contains('collapsed')) {
          ensureChildren(kids); kids.classList.remove('collapsed'); twirl.textContent = '▾';
        } else { kids.classList.add('collapsed'); twirl.textContent = '▸'; }
      });
      cbx.addEventListener('click', function (e) { e.stopPropagation(); });
      cbx.addEventListener('change', function () {
        allMeshes.forEach(function (m) { m.userData.cbxVisible = cbx.checked; });
        comps.forEach(function (c) { c.userData.cbxVisible = cbx.checked; });
        kids.querySelectorAll('.tree-row[data-id] .cbx').forEach(function (c2) { c2.checked = cbx.checked; });
        applyVisibility(); refreshTreeChecks();
      });
      cbx.checked = allMeshes.length > 0 && allMeshes.every(function (m) { return m.userData.cbxVisible !== false; });
      parentEl.appendChild(item);
    }

    // v3.7.5：多级维度树——末级到"系统类型"为止，不再展开到构件。
    // 楼层=楼层→系统分类→系统类型；专业=专业→系统分类→系统类型；系统=系统分类→系统类型。
    function buildDimTree(mode, container) {
      var floorH = parseFloat($('floorHeight') ? $('floorHeight').value : '3') || 3;
      var levels;
      if (mode === 'system') {
        levels = [
          { name: '系统分类', get: getSysClass },
          { name: '系统类型', get: getSysType }
        ];
      } else if (mode === 'discipline') {
        levels = [
          { name: '专业', get: detectDiscipline },
          { name: '系统分类', get: getSysClass },
          { name: '系统类型', get: getSysType }
        ];
      } else { // floor
        levels = [
          { name: '楼层', get: function (o) { return detectFloor(o, floorH); }, sort: floorKeySort },
          { name: '系统分类', get: getSysClass },
          { name: '系统类型', get: getSysType }
        ];
      }
      // 递归分桶：node = { _meshes:[], children:{} }
      var root = { _meshes: [], children: {} };
      if (currentModel) currentModel.traverse(function (o) {
        if (!o.isMesh) return;
        var cur = root;
        for (var i = 0; i < levels.length; i++) {
          var k = levels[i].get(o) || '未分类';
          if (!cur.children[k]) cur.children[k] = { _meshes: [], children: {} };
          cur.children[k]._meshes.push(o);
          cur = cur.children[k];
        }
      });
      if (!Object.keys(root.children).length) {
        container.innerHTML = '<div class="tree-empty">未识别到可分组构件</div>';
        return;
      }
      function sortKeys(arr, level) {
        return arr.sort(function (a, b) {
          var ua = /^未/.test(a), ub = /^未/.test(b);
          if (ua !== ub) return ua ? 1 : -1;
          if (level && level.sort) return level.sort(a, b);
          return a.localeCompare(b, 'zh-CN');
        });
      }
      function frameGroup(meshes) {
        var box = new THREE.Box3();
        meshes.forEach(function (m) { box.expandByObject(m); });
        if (!box.isEmpty()) frameObject(box);
      }
      function buildLevel(node, depth, path, parentEl) {
        var level = levels[depth];
        var ks = sortKeys(Object.keys(node.children), level);
        ks.forEach(function (k) {
          var sub = node.children[k];
          var meshes = sub._meshes;
          var fullKey = mode + ':' + path + (path ? '|' : '') + k;
          var isLeaf = (depth === levels.length - 1);
          var item = document.createElement('div'); item.className = 'tree-item group-item' + (isLeaf ? ' leaf-group' : '');
          var row = document.createElement('div'); row.className = 'tree-row group-row';
          row.dataset.synthetic = '1'; row.dataset.group = fullKey;
          var twirl = document.createElement('span');
          var cbx = document.createElement('input'); cbx.type = 'checkbox'; cbx.className = 'cbx group-cbx';
          cbx.addEventListener('click', function (e) { e.stopPropagation(); });
          var lbl = document.createElement('span'); lbl.className = 'lbl';
          lbl.textContent = k + ' (' + meshes.length + ')';
          lbl.title = level.name + '：' + k + ' · ' + meshes.length + ' 个构件';
          var expBtn = document.createElement('button'); expBtn.className = 'exp-btn'; expBtn.textContent = '⤓';
          expBtn.title = '导出该' + level.name + '下全部构件为 GLB（保留世界位置）'; expBtn.dataset.group = fullKey;
          groupRows[fullKey] = { meshes: meshes, name: k };
          var kids = null;
          if (isLeaf) {
            twirl.className = 'twirl leaf'; twirl.textContent = '•';
            lbl.addEventListener('click', function (e) { e.stopPropagation(); frameGroup(meshes); });
          } else {
            twirl.className = 'twirl'; twirl.textContent = '▸';
            kids = document.createElement('div'); kids.className = 'tree-children collapsed';
            var gkey = nextLazyKey();
            kids.dataset.lazy = gkey;
            lazyBuilders[gkey] = function () {
              var frag = document.createDocumentFragment();
              buildLevel(sub, depth + 1, path + (path ? '|' : '') + k, frag);
              kids.appendChild(frag);
            };
            twirl.addEventListener('click', function (e) {
              e.stopPropagation();
              if (kids.classList.contains('collapsed')) {
                ensureChildren(kids); kids.classList.remove('collapsed'); twirl.textContent = '▾';
              } else { kids.classList.add('collapsed'); twirl.textContent = '▸'; }
            });
          }
          row.appendChild(twirl); row.appendChild(cbx); row.appendChild(lbl); row.appendChild(expBtn);
          item.appendChild(row); if (kids) item.appendChild(kids);
          cbx.addEventListener('change', function () {
            meshes.forEach(function (m) { m.userData.cbxVisible = cbx.checked; });
            if (kids) kids.querySelectorAll('.tree-row[data-id] .cbx').forEach(function (c) { c.checked = cbx.checked; });
            applyVisibility();
            refreshTreeChecks();
          });
          cbx.checked = meshes.length > 0 && meshes.every(function (m) { return m.userData.cbxVisible !== false; });
          parentEl.appendChild(item);
        });
      }
      buildLevel(root, 0, '', container);
    }

    function familyLeafCount(data) {
      if (Array.isArray(data)) return data.length;
      var n = 0;
      for (var k in data) { if (data.hasOwnProperty(k)) n += data[k].length; }
      return n;
    }

    // 收集分组下全部真实 mesh（族类别级 data 为 {族名: Mesh[]}，族级为 Mesh[]）
    function familyAllMeshes(data) {
      if (Array.isArray(data)) return data.slice();
      var out = [];
      for (var k in data) { if (data.hasOwnProperty(k)) out = out.concat(data[k]); }
      return out;
    }

    // v3.11.0：四页签统一增加「全部」上级目录，方便整体显隐与导出
    function wrapWithAllRoot(allMeshes) {
      if (!allMeshes.length || container.querySelector('.tree-empty')) return;
      var existing = Array.prototype.slice.call(container.childNodes);
      if (!existing.length) return;
      var allKey = mode + ':all';
      var item = document.createElement('div'); item.className = 'tree-item group-item all-root';
      var row = document.createElement('div'); row.className = 'tree-row group-row all-row';
      row.dataset.synthetic = '1'; row.dataset.group = allKey;
      var twirl = document.createElement('span'); twirl.className = 'twirl'; twirl.textContent = '▾';
      var cbx = document.createElement('input'); cbx.type = 'checkbox'; cbx.className = 'cbx group-cbx';
      cbx.addEventListener('click', function (e) { e.stopPropagation(); });
      var lbl = document.createElement('span'); lbl.className = 'lbl';
      lbl.textContent = '全部 (' + allMeshes.length + ')';
      lbl.title = '全部构件 · 勾选控制整体显隐';
      var expBtn = document.createElement('button'); expBtn.className = 'exp-btn'; expBtn.textContent = '⤓';
      expBtn.title = '导出全部构件为 GLB（保留世界位置）'; expBtn.dataset.group = allKey;
      groupRows[allKey] = { meshes: allMeshes, name: '全部' };
      var kids = document.createElement('div'); kids.className = 'tree-children';
      existing.forEach(function (n) { kids.appendChild(n); });
      twirl.addEventListener('click', function (e) {
        e.stopPropagation();
        if (kids.classList.contains('collapsed')) { kids.classList.remove('collapsed'); twirl.textContent = '▾'; }
        else { kids.classList.add('collapsed'); twirl.textContent = '▸'; }
      });
      cbx.addEventListener('change', function () {
        allMeshes.forEach(function (m) { m.userData.cbxVisible = cbx.checked; });
        if (currentModel) currentModel.traverse(function (o) {
          if (o.userData && o.userData.componentRoot) o.userData.cbxVisible = cbx.checked;
        });
        applyVisibility();
        refreshTreeChecks();
      });
      cbx.checked = allMeshes.every(function (m) { return m.userData.cbxVisible !== false; });
      row.appendChild(twirl); row.appendChild(cbx); row.appendChild(lbl); row.appendChild(expBtn);
      item.appendChild(row); item.appendChild(kids);
      container.appendChild(item);
    }

    if (mode === 'family') {
      // 项目浏览器保持 Revit 原生分类逻辑（类别 → 族 → 类型）不变；
      // 通用 GLB 的整件层级/默认分类统一放在新增的「默认分类」页签，互不影响。
      treeGenericMode = false;
      if (currentModel) currentModel.traverse(function (o) {
        if (o.userData && o.userData.componentRoot) delete o.userData.componentRoot;
      });
      buildFamilyTreeInto(container);
    } else if (mode === 'default') {
      // 新增「默认分类」页签：Revit 模型沿用真实类别树；无 Revit 属性的通用 GLB
      // 按默认分类（电脑与显示设备/办公家具/...）→ 整件组件 → 零件展示。
      if (modelHasBimProps()) {
        treeGenericMode = false;
        buildFamilyTreeInto(container);
      } else {
        treeGenericMode = true;
        buildGenericDefaultTreeInto(container);
      }
    } else if (mode === 'system' || mode === 'discipline' || mode === 'floor') {
      treeGenericMode = false;
      // v3.7.5：三页签统一多级分组，末级到"系统类型"为止（不展开到构件）
      buildDimTree(mode, container);
    } else {
      // tree 模式已移除（v2.9）；任何未知/旧值兜底到项目浏览器
      if (mode === 'tree') return buildComponentTree(root, 'family');
    }
    if (mode === 'family' || mode === 'default' || mode === 'system' || mode === 'discipline' || mode === 'floor') {
      var allMeshes = [];
      if (currentModel) currentModel.traverse(function (o) { if (o.isMesh) allMeshes.push(o); });
      wrapWithAllRoot(allMeshes);
    }
    syncDimModeButtons(currentTreeMode);
    computeDims();
    refreshTreeRowDisplay();
  }

  // 惰性：确保容器子 DOM 已建（仅首次展开执行）。全局，供 treeExpandAll 调用。
  function ensureChildren(kids) {
    var key = kids.getAttribute && kids.getAttribute('data-lazy');
    if (!key || !lazyBuilders[key]) return;
    var fn = lazyBuilders[key];
    delete lazyBuilders[key];
    kids.removeAttribute('data-lazy');
    fn();
    if (searchQuery) refreshTreeRowDisplay();
  }

  function treeForEachNode(fn) {
    for (var id in treeNodes) { if (treeNodes.hasOwnProperty(id)) fn(treeNodes[id]); }
  }

  function treeSetAll(visible) {
    // 遍历模型全部节点（含未建 DOM 的惰性节点），保证全选真正覆盖所有构件
    // v3.32.0：只改真实构件节点（mesh / 带 element_id），不再把场景根与中间 Group 置 false，
    //          否则「全不选后再单独勾一个分组」会被祖先 cbx 级联永久挡住。
    if (currentModel) currentModel.traverse(function (o) {
      if (!o.userData) return;
      if (o.isMesh || (o.userData && (o.userData.element_id || o.userData.componentRoot))) o.userData.cbxVisible = visible;
    });
    applyVisibility();
    refreshTreeChecks();
  }

  function refreshTreeChecks() {
    var rows = $('treeBody').querySelectorAll('.tree-row');
    rows.forEach(function (row) {
      if (row.dataset.synthetic) {
        // v3.11.0：按 groupRows 的真实 mesh 勾选态计算，不受惰性展开影响（含「全部」行）
        var gcbx = row.querySelector('.cbx');
        var g = groupRows[row.dataset.group];
        if (gcbx && g && g.meshes && g.meshes.length) {
          gcbx.checked = g.meshes.every(function (m) { return m.userData.cbxVisible !== false; });
        }
        return;
      }
      var o = treeNodes[row.dataset.id];
      if (o) row.querySelector('.cbx').checked = (o.userData.cbxVisible !== false);
    });
  }

  function treeExpandAll(expand) {
    var body = $('treeBody');
    if (!expand) {
      // 全部收起：直接加 collapsed，不做任何惰性建（快）
      body.querySelectorAll('.tree-children').forEach(function (k) { k.classList.add('collapsed'); });
      body.querySelectorAll('.twirl:not(.leaf)').forEach(function (t) { t.textContent = '▸'; });
      return;
    }
    // 全部展开：惰性逐层展开，超过 MAX 行时停止并提示，避免上万 DOM 卡死
    var MAX = 2000;
    var built = 0;
    body.querySelectorAll('.tree-children').forEach(function (k) { k.classList.remove('collapsed'); });
    body.querySelectorAll('.twirl:not(.leaf)').forEach(function (t) { t.textContent = '▾'; });
    function expandLazy() {
      var pending = body.querySelectorAll('.tree-children[data-lazy]');
      if (!pending.length || built >= MAX) {
        if (built >= MAX && pending.length) {
          showTreeHint('已展开 ' + built + ' 行；为保持流畅，剩余目录请逐级点击展开。');
        }
        return;
      }
      var n = 0;
      for (var i = 0; i < pending.length && n < 300 && built < MAX; i++) {
        var k = pending[i];
        ensureChildren(k);
        built++; n++;
      }
      if (pending.length && built < MAX) requestAnimationFrame(expandLazy);
      else if (built >= MAX) showTreeHint('已展开 ' + built + ' 行；为保持流畅，剩余目录请逐级点击展开。');
    }
    expandLazy();
  }

  function showTreeHint(msg) {
    var el = $('treeHint');
    if (!el) {
      el = document.createElement('div'); el.id = 'treeHint';
      el.style.cssText = 'padding:6px 10px;margin:6px 0;font-size:12px;color:var(--text-dim);background:rgba(79,209,255,.08);border:1px solid var(--glass-border);border-radius:6px;';
      var body = $('treeBody');
      if (body && body.parentNode) body.parentNode.insertBefore(el, body);
    }
    el.textContent = msg;
    el.style.display = 'block';
  }

  // v3.39.0：构件树页签切换统一入口（UI 点击 / 点击模型跳转共用）
  function syncDimModeButtons(mode) {
    var seg = $('dimMode');
    if (seg) Array.prototype.forEach.call(seg.querySelectorAll('.seg-btn'), function (b) {
      b.classList.toggle('active', b.dataset.mode === mode);
    });
    // v3.39.6：「估算层高」滑块只在「楼层」页签显示——它仅是无标高/楼层名构件的高度估算兜底，
    // 在其余页签下调节不会改变分组，常显反而误导用户。
    if ($('floorHeightRow')) $('floorHeightRow').style.display = (mode === 'floor') ? '' : 'none';
  }
  function switchTreeMode(mode) {
    if (!currentModel || !mode || mode === currentTreeMode) return;
    currentTreeMode = mode;
    syncDimModeButtons(mode);
    buildComponentTree(currentModel, mode);
    // v3.32.0：页签切换后重算管井可见性联动（专业/系统页签启用，其余页签恢复原显隐）
    applyVisibility();
  }

  // v3.39.0：点击模型构件 → 项目浏览器自动跳到对应构件
  //   1) 不在「项目浏览器」页签时自动切回；2) 清空树搜索过滤；3) 按 类别→族→类型 逐级展开惰性目录；
  //   4) 选中对应叶子行并滚动到可视区中部。
  function treeRowByGroup(groupKey) {
    var rows = $('treeBody').querySelectorAll('.tree-row');
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset && rows[i].dataset.group === groupKey) return rows[i];
    }
    return null;
  }
  function openTreeRow(row) {
    if (!row) return;
    var item = row.parentNode;
    if (!item) return;
    var kids = null;
    for (var i = 0; i < item.children.length; i++) {
      if (item.children[i].classList && item.children[i].classList.contains('tree-children')) { kids = item.children[i]; break; }
    }
    if (!kids) return;
    ensureChildren(kids);
    kids.classList.remove('collapsed');
    var twirl = row.querySelector('.twirl');
    if (twirl && !twirl.classList.contains('leaf')) twirl.textContent = '▾';
  }
  function expandAncestorsForRow(row) {
    var el = row;
    while (el && el.id !== 'treeBody' && el !== document.body) {
      var p = el.parentNode;
      if (p && p.classList && p.classList.contains('tree-children')) {
        ensureChildren(p);
        p.classList.remove('collapsed');
        var pr = p.previousElementSibling;
        if (pr && pr.classList && pr.classList.contains('tree-row')) {
          var tw = pr.querySelector('.twirl');
          if (tw && !tw.classList.contains('leaf')) tw.textContent = '▾';
        }
      }
      el = p;
    }
  }
  function treeRowForObject(obj) {
    var id = obj && obj.userData && obj.userData.treeId;
    if (!id || treeNodes[id] !== obj) return null;   // 旧页签遗留的 treeId 可能撞号，必须校验节点身份
    return $('treeBody').querySelector('.tree-row[data-id="' + id + '"]');
  }
  function revealInFamilyTree(obj) {
    if (!currentModel || !obj) return;
    try {
      // v3.39.4：Revit 模型定位到「项目浏览器」，通用 GLB 定位到「默认分类」页签
      var genericObj = !modelHasBimProps();
      var targetMode = genericObj ? 'default' : 'family';
      if (currentTreeMode !== targetMode) switchTreeMode(targetMode);
      // 树内搜索文本可能把目标行隐藏；点击模型定位时清空过滤，保证树路径可见
      if (searchQuery) {
        searchQuery = '';
        if ($('treeSearch')) $('treeSearch').value = '';
        refreshTreeRowDisplay();
      }
      var row = treeRowForObject(obj);
      if (!row) {
        if (genericObj) {
          // 通用 GLB：先展开默认分类目录，再定位整件组件行
          var gcomp = pickComponentOf(obj);
          var gcat = genericCategoryOf(gcomp);
          var gcatRow = treeRowByGroup('gcat:' + gcat);
          if (gcatRow) openTreeRow(gcatRow);
          row = treeRowForObject(gcomp) || treeRowForObject(obj);
        } else {
          var cat = detectFamilyCategory(obj);
          var rp = realProps(obj);
          var fam = rp['类型名称'] || rp['Type Name'] || extractFamilyName(obj.name || '');
          var catRow = treeRowByGroup('family:' + cat);
          if (catRow) {
            openTreeRow(catRow);
            var famRow = treeRowByGroup('family:' + cat + '|' + fam);
            if (famRow) openTreeRow(famRow);
          }
          row = treeRowForObject(obj);
        }
      }
      if (!row) return;
      expandAncestorsForRow(row);   // 目标行可能已建但在折叠的目录里，逐级展开祖先
      if (selectedRow) selectedRow.classList.remove('selected');
      row.classList.add('selected');
      selectedRow = row;
      if (row.scrollIntoView) row.scrollIntoView({ block: 'center', inline: 'nearest' });
    } catch (err) { /* 定位失败不影响三维选中 */ }
  }

  // v3.33.0：搜索框支持按节点名 / element_id 直接定位构件
  //   element_3327467_p1 / element_3327467 / 3327467 → 选中 + 相机聚焦 + 右侧属性面板
  function locateByElementQuery(raw) {
    if (!currentModel) return false;
    var q = String(raw || '').trim();
    if (!/^(element[_-]?)?\d{3,}([_-][a-z0-9]+)?$/i.test(q)) return false;
    var s = q.toLowerCase();
    var idm = q.match(/\d{3,}/);
    var eid = idm ? idm[0] : '';
    var exact = null, byId = null;
    currentModel.traverse(function (o) {
      if (!o.isMesh) return;
      var nm = String(o.name || '').toLowerCase();
      var oeid = String((o.userData && o.userData.element_id) || '');
      if (!exact && nm === s) exact = o;
      if (!byId && eid && oeid === eid && !/_p\d+$/i.test(nm)) byId = o;
    });
    var target = exact || byId;
    if (!target) return false;
    // 若当前被树勾选/筛选隐藏，先恢复其自身可见性，保证定位后能看到
    if (target.visible === false) {
      target.userData.cbxVisible = true;
      applyVisibility();
      refreshTreeChecks();
    }
    selectObject(target);
    try { frameObject(new THREE.Box3().setFromObject(target)); } catch (e) { /* ignore */ }
    var hidden = (target.visible === false);
    setStatus('已定位构件：' + (target.name || '') + (hidden ? '（当前筛选下不可见）' : ''));
    return true;
  }

  function treeSearch(q) {
    // 输入 element 节点名 / id 时优先按构件定位（命中后不做树文本过滤，保持树原样）
    if (locateByElementQuery(q)) { searchQuery = ''; return; }
    searchQuery = (q || '').trim().toLowerCase();
    refreshTreeRowDisplay();
  }

  // ======== 多维度筛选（楼层 / 专业 / 层级）========
  // 三个维度均从构件名称 / 空间位置自动推导（通用 GLB 无 BIM 元数据，故采用启发式）。

  // ======== 项目浏览器：Revit 族类别 / 族名推断 ========
  // 规则按“更具体优先”排列；从构件自身及祖先名称拼接后匹配。
  var REVIT_CAT_RULES = [
    ['幕墙', ['幕墙', 'curtainwall', 'curtain wall']],
    ['栏杆扶手', ['栏杆', '扶手', 'railing', 'handrail', 'balustrade']],
    ['楼梯', ['楼梯', 'stair']],
    ['门', ['门', 'door', 'gate', 'entry']],
    ['窗', ['窗', 'window', 'glazing']],
    ['天花板', ['天花板', '吊顶', 'ceiling']],
    ['屋顶', ['屋顶', '屋面', 'roof']],
    ['楼板', ['楼板', '地板', '地面', 'slab', 'floorslab']],
    ['墙', ['墙', 'wall', 'partition']],
    ['柱', ['柱', 'column', 'pier']],
    ['梁', ['梁', 'beam', 'girder']],
    ['基础', ['基础', 'foundation', 'footing']],
    ['风管', ['风管', 'duct', 'ventilation']],
    ['电缆桥架', ['桥架', 'tray', 'cable']],
    ['管道', ['管道', '水管', 'pipe', 'plumbing']],
    ['照明设备', ['照明', '灯具', 'light', 'lamp']],
    ['家具', ['家具', '椅', '桌', '沙发', '柜', '床', 'chair', 'table', 'sofa', 'cabinet', 'furniture', 'desk']],
    ['绿化景观', ['绿化', '景观', '植物', '树', 'plant', 'tree', 'landscape']],
    ['机械设备', ['设备', 'equipment', 'machine', 'pump', 'fan']]
  ];

  function detectFamilyCategory(o) {
    // 真实 Revit 类别优先（v2.5）
    var cat = realProps(o)['类别'] || realProps(o)['Category'];
    if (cat) { markSource(o, 'family', 'revit'); return String(cat); }
    // 回退：名称关键词推断
    var names = [], p = o;
    while (p) { if (p.name) names.push(p.name); p = p.parent; }
    var s = names.join(' ').toLowerCase();
    for (var i = 0; i < REVIT_CAT_RULES.length; i++) {
      var kws = REVIT_CAT_RULES[i][1];
      for (var j = 0; j < kws.length; j++) {
        if (s.indexOf(kws[j]) !== -1) { markSource(o, 'family', 'inferred'); return REVIT_CAT_RULES[i][0]; }
      }
    }
    markSource(o, 'family', 'inferred');
    return '其他';
  }

  function stripLeadingNumber(s) {
    return (s || '').replace(/^\d+[\-_\.\s]+/, '').trim();
  }

  // 族名 = 去掉编号前缀、LOD/网格/版本等技术后缀、尺寸后缀、尾部编号后的语义主干
  function extractFamilyName(name) {
    var s = stripLeadingNumber(name);
    s = s.replace(/[\-_\s]*(lod\d+|mesh|geo|v\d+(\.\d+)?|final|high|low|hi|lo)$/i, '');
    s = s.replace(/[\-_\s]*\d+\s*[x×\*]\s*\d+(\.\d+)?$/i, '');
    s = s.replace(/[\-_\s]+\d+$/, '');
    s = s.trim().replace(/[\-_\s]+$/, '');
    return s || (name || '未命名族');
  }

  var DISC_RULES = [
    ['暖通', ['暖通', '空调', '通风', 'hvac', '制冷', 'cooling', 'vent', '新风']],
    ['给排水', ['给排水', '给水', '排水', '消防', '喷淋', '水', 'pipe', 'water', 'plumb', 'sanitary']],
    ['电气', ['电气', '强电', '弱电', '照明', '桥架', '电缆', '配电', 'electric', 'light', 'power']],
    ['结构', ['结构', '柱', '梁', '板', '基础', '框架', '钢筋', '桁架', '钢', '砼', '混凝土', 'slab', 'beam', 'column', 'struct', 'foundation']],
    ['建筑', ['建筑', '门', '窗', '幕墙', '装饰', '装修', '吊顶', '地面', '墙面', '外墙', '内墙', 'arch', 'curtain', 'facade', 'wall', 'door', 'window']],
    ['机电', ['机电', 'mep', '设备', 'equipment']]
  ];

  function depthOf(o) {
    var d = 0, p = o.parent;
    while (p && p !== currentModel) { d++; p = p.parent; }
    return d + 1;
  }

  // ======== 真实属性优先：从 GLB 节点 revit_properties_zh 读取（v2.5） ========
  // 维度视图 / 属性面板 / 着色共用同一套权威数据；属性缺失时回退到启发式推断。
  function realProps(o) {
    var u = o.userData || {};
    return u.revit_properties_zh || u.revit_properties || {};
  }
  // v3.7.5：维度树末级取值——系统分类 / 系统类型（真实属性优先，引擎原值 '$' 视为未分）
  function getSysClass(o) {
    var rp = realProps(o), u = o.userData || {};
    return rp['系统分类'] || u.mep_system_classification || '未分系统';
  }
  function getSysType(o) {
    var rp = realProps(o), u = o.userData || {};
    var t = rp['系统类型'] || u.mep_system_type;
    return (t && t !== '$') ? t : '未分类型';
  }
  function markSource(o, dim, src) {
    var u = o.userData || (o.userData = {});
    if (!u.dimSource) u.dimSource = {};
    u.dimSource[dim] = src;   // 'revit' = 真实属性；'inferred' = 启发式推断
  }
  function realFloor(level) {
    if (!level) return '';
    var s = String(level).trim();
    var m;
    if ((m = s.match(/B(\d+)/i))) return 'B' + m[1];
    if ((m = s.match(/(\d+)\s*F/i))) return m[1] + 'F';
    if ((m = s.match(/F(\d+)/i))) return 'F' + m[1];
    if ((m = s.match(/(\d+)\s*层/))) return m[1] + '层';
    return s;   // 原样（如 "B4"）
  }
  // 系统类型 → 专业（精确映射，优先于关键词猜测）
  function sysTypeToDiscipline(sysType, sysClass) {
    var s = String(sysType || '') + ' ' + String(sysClass || '');
    // v3.7.2：更具体的规则在前，避免"采暖热水供水"含"水"被给排水抢先命中。
    if (/燃气|gas/i.test(s)) return '燃气';
    if (/采暖|供暖|热水|冷冻水|冷却水|空调|通风|送风|回风|新风|排风|排烟|防排烟|暖通|hvac|vent/i.test(s)) return '暖通';
    if (/给排水|给水|排水|消防|喷淋|污水|雨水|废水|中水| plumbing|water|sewer/i.test(s)) return '给排水';
    if (/电气|强电|弱电|照明|桥架|电缆|配电|electric|power/i.test(s)) return '电气';
    return '';
  }

  function detectFloor(o, floorH) {
    var lv = realProps(o)['标高'];
    if (lv) { markSource(o, 'floor', 'revit'); return realFloor(lv); }
    var names = [], p = o;
    while (p) { if (p.name) names.push(p.name); p = p.parent; }
    var s = names.join(' ');
    var m;
    if ((m = s.match(/\bB(\d+)\b/i))) { markSource(o, 'floor', 'inferred'); return 'B' + m[1]; }
    if ((m = s.match(/(\d+)\s*F\b/i))) { markSource(o, 'floor', 'inferred'); return m[1] + 'F'; }
    if ((m = s.match(/\bF(\d+)\b/i))) { markSource(o, 'floor', 'inferred'); return 'F' + m[1]; }
    if ((m = s.match(/\bLevel\s*(\d+)/i))) { markSource(o, 'floor', 'inferred'); return 'L' + m[1]; }
    if ((m = s.match(/(\d+)\s*层/))) { markSource(o, 'floor', 'inferred'); return m[1] + '层'; }
    if ((m = s.match(/\bL(\d+)\b/i))) { markSource(o, 'floor', 'inferred'); return 'L' + m[1]; }
    if (bounds) {
      var box = new THREE.Box3().setFromObject(o);
      if (!box.isEmpty()) {
        var cy = box.getCenter(new THREE.Vector3()).y;
        var idx = Math.floor((cy - bounds.min.y) / floorH);
        if (idx < 0) idx = 0;
        markSource(o, 'floor', 'inferred');
        return (idx + 1) + 'F';
      }
    }
    markSource(o, 'floor', 'inferred');
    return '1F';
  }

  function detectDiscipline(o) {
    var rp = realProps(o);
    // 1) 系统类型/分类精确映射（最权威）
    var bySys = sysTypeToDiscipline(rp['系统类型'] || (o.userData || {}).mep_system_type,
                                    rp['系统分类'] || (o.userData || {}).mep_system_classification);
    if (bySys) { markSource(o, 'disc', 'revit'); return bySys; }
    // 2) 真实类别映射
    var cat = rp['类别'] || rp['Category'];
    var byCat = categoryToDiscipline(cat);
    if (byCat) { markSource(o, 'disc', 'revit'); return byCat; }
    // 3) 回退：名称关键词
    var names = [], p = o;
    while (p) { if (p.name) names.push(p.name); p = p.parent; }
    var s = names.join(' ').toLowerCase();
    for (var i = 0; i < DISC_RULES.length; i++) {
      var kws = DISC_RULES[i][1];
      for (var j = 0; j < kws.length; j++) { if (s.indexOf(kws[j].toLowerCase()) !== -1) { markSource(o, 'disc', 'inferred'); return DISC_RULES[i][0]; } }
    }
    markSource(o, 'disc', 'inferred');
    return '其他';
  }

  // 真实 Revit 类别 → 专业
  function categoryToDiscipline(cat) {
    if (!cat) return '';
    var s = String(cat);
    if (/风管|管道|水管|管件|风口|风阀|阀门|duct|pipe|plumb|sprinkler|消防/i.test(s)) {
      // 风管/管道无法仅凭类别细分，交给系统类型；这里给一级归属
      return '机电';
    }
    if (/墙|柱|梁|板|基础|楼|结构|column|beam|slab|wall|foundation/i.test(s)) return '结构';
    if (/门|窗|幕墙|天花板|屋顶|装饰|door|window|curtain|ceiling/i.test(s)) return '建筑';
    if (/桥架|电缆|照明|灯具|配电|electric|light|cable/i.test(s)) return '电气';
    if (/设备|机械|equipment|machine/i.test(s)) return '机电';
    return '';
  }

  function floorKeySort(a, b) {
    function parse(k) { var m = k.match(/([A-Za-z]*)(\d+)/); return m ? [m[1], parseInt(m[2], 10)] : [k, 0]; }
    var pa = parse(a), pb = parse(b);
    if (pa[0] !== pb[0]) return pa[0] < pb[0] ? -1 : 1;
    return pa[1] - pb[1];
  }

  function computeDims() {
    var floorH = parseFloat($('floorHeight') ? $('floorHeight').value : '3') || 3;
    if ($('floorHeightVal')) $('floorHeightVal').textContent = floorH.toFixed(1);
    var f = {}, d = {}, l = {}, sys = {};
    treeForEachNode(function (o) {
      var lvl = depthOf(o); o.userData.dimLevel = lvl; l['L' + lvl] = (l['L' + lvl] || 0) + 1;
      var fl = detectFloor(o, floorH); o.userData.dimFloor = fl; f[fl] = (f[fl] || 0) + 1;
      var dc = detectDiscipline(o); o.userData.dimDisc = dc; d[dc] = (d[dc] || 0) + 1;
      var sk = detectSystem(o); o.userData.dimSystem = sk;
      if (sk) sys[sk] = (sys[sk] || 0) + 1;
    });
    dimMeta.floors = Object.keys(f).sort(floorKeySort);
    dimMeta.discs = Object.keys(d);
    dimMeta.levels = Object.keys(l).sort();
    dimMeta.systems = Object.keys(sys).sort(function (a, b) { return sys[b] - sys[a]; });
    dimCounts = { f: f, d: d, l: l, s: sys };
  }

  // 系统维度键：系统分类 > 系统类型 > 系统名称；无系统返回空
  function detectSystem(o) {
    var rp = realProps(o);
    var u = o.userData || {};
    var cls = rp['系统分类'] || u.mep_system_classification;
    var type = rp['系统类型'] || u.mep_system_type;
    var name = rp['系统名称'] || u.mep_system;
    var key = cls || type || name;
    if (!key) return '';
    markSource(o, 'system', 'revit');
    return String(key);
  }

  // ======== v3.32.0：专业 / 系统页签筛选 → 管井按「可见性」组联动显隐 ========
  function wellIsYes(v) {
    return v === true || v === 1 || v === '是' || v === 'Yes' || v === 'True';
  }
  function nodeVisibility(o) {
    var u = o.userData || {};
    var g = u.revit_properties_grouped || {};
    if (g['可见性'] && typeof g['可见性'] === 'object') return g['可见性'];
    // 兼容旧 GLB：单字复选字段可能平铺在 revit_properties_zh / revit_properties
    var flat = u.revit_properties_zh || u.revit_properties || {};
    var out = null;
    for (var i = 0; i < WELL_PROFILE_KEYS.length; i++) {
      var k = WELL_PROFILE_KEYS[i];
      if (flat[k] !== undefined) { out = out || {}; out[k] = flat[k]; }
    }
    return out;
  }
  function sysTextOf(o) {
    var u = o.userData || {};
    var g = u.revit_properties_grouped || {};
    var mech = g['机械'] || {}, txt = g['文字'] || {};
    return {
      cls: String(mech['系统分类'] || u.mep_system_classification || '').trim(),
      type: String(mech['系统类型'] || txt['系统类型'] || u.mep_system_type || '').trim(),
      name: String(mech['系统名称'] || u.mep_system || '').trim(),
      text: [mech['系统分类'], mech['系统类型'], mech['系统名称'],
             txt['系统分类'], txt['系统类型'],
             u.mep_system_classification, u.mep_system_type, u.mep_system].join(' ')
    };
  }
  function wellProfilesOf(o) {
    var t = sysTextOf(o), i;
    // 1) 系统类型（或分类）优先：每个构件只归入一个专业，避免脏数据（如系统类型=雨水、名称=XH 2）误扩专业集合
    var probe = (t.type && t.type !== '$') ? t.type : t.cls;
    if (probe) {
      for (i = 0; i < WELL_TYPE_RULES.length; i++) {
        if (WELL_TYPE_RULES[i][0].test(probe)) return [WELL_TYPE_RULES[i][1]];
      }
    }
    // 2) 回退：系统名称前缀（如 W 3 / Y 31 / Jz 2 / Xs 4 / ZJ 7）
    if (t.name) {
      for (i = 0; i < WELL_PREFIX_RULES.length; i++) {
        if (WELL_PREFIX_RULES[i][0].test(t.name)) return [WELL_PREFIX_RULES[i][1]];
      }
    }
    return [];
  }
  // 联动规则：
  //   在「专业」「系统」「楼层」三个含系统分组的页签启用（项目浏览器不联动）；
  //   当系统构件存在被隐藏（即用户正在按专业/系统筛选）时：
  //   active = 当前可见系统构件所对应的专业集合（污/废/给/雨/燃/电/消）
  //   管井 visible = 其「可见性」为“是”的项与 active 有交集（与树勾选取交集，不覆盖全显状态）
  function applyWellVisibilityLink() {
    if (!currentModel) return;
    // v3.32.1：专业 / 系统 / 楼层 三个含「系统分类/系统类型」的页签均启用联动；项目浏览器不联动
    if (currentTreeMode !== 'discipline' && currentTreeMode !== 'system' && currentTreeMode !== 'floor') return;
    var active = {}, hasHiddenSys = false;
    currentModel.traverse(function (o) {
      if (!o.isMesh) return;
      if (nodeVisibility(o)) return;                 // 管井自身不参与统计
      var u = o.userData || {};
      if (!u.element_id) return;                     // 纯容器节点
      var t = sysTextOf(o);
      if (!t.text.trim()) return;                    // 无系统信息的建筑/结构构件不参与
      if (o.visible === false) { hasHiddenSys = true; return; }
      wellProfilesOf(o).forEach(function (k) { active[k] = 1; });
    });
    if (!hasHiddenSys) return;                       // 未形成专业/系统筛选 → 管井保持原样
    currentModel.traverse(function (o) {
      if (!o.isMesh) return;
      var vis = nodeVisibility(o);
      if (!vis) return;
      var hit = false;
      for (var k in vis) {
        if (WELL_PROFILE_KEYS.indexOf(k) !== -1 && wellIsYes(vis[k]) && active[k]) { hit = true; break; }
      }
      o.visible = hit;                               // 以「可见性 ∩ 当前筛选专业」为准
    });
  }

  // 计算并写入最终可见性：自身 + 全部祖先的勾选状态（级联）。维度视图只重组列表，不额外过滤
  function applyVisibility() {
    if (!currentModel) return;
    // 遍历模型全部节点（含惰性未建 DOM 的节点），保证显隐级联完整
    currentModel.traverse(function (o) {
      var cbxOk = true, p = o.parent;
      while (p && p !== currentModel.parent) {
        // v3.32.0：只认构件级祖先（mesh / element_id）的勾选，容器 Group 不参与级联
        if (p.userData && p.userData.cbxVisible === false && (p.isMesh || p.userData.element_id || p.userData.componentRoot)) { cbxOk = false; break; }
        p = p.parent;
      }
      var selfCbx = (o.userData.cbxVisible !== false);
      o.visible = (selfCbx && cbxOk);
    });
    // v3.32.0：专业 / 系统页签筛选时，管井按「可见性」组联动显隐
    applyWellVisibilityLink();
    invalidateShadows();
  }

  // 树行显示：仅受搜索文本控制（维度视图靠重新分组呈现，不做额外过滤）
  function refreshTreeRowDisplay() {
    var q = (searchQuery || '').trim().toLowerCase();
    var items = Array.prototype.slice.call($('treeBody').querySelectorAll('.tree-item'));
    if (!q) { items.forEach(function (it) { it.style.display = ''; }); return; }
    for (var i = items.length - 1; i >= 0; i--) {
      var item = items[i];
      var row = item.querySelector('.tree-row');
      var lbl = row ? row.querySelector('.lbl') : null;
      var kids = item.querySelector('.tree-children');
      var selfHit = (lbl && lbl.textContent.toLowerCase().indexOf(q) !== -1);
      var childHit = false;
      if (kids) { kids.querySelectorAll('.lbl').forEach(function (l) { if (l.textContent.toLowerCase().indexOf(q) !== -1) childHit = true; }); }
      var show = (selfHit || childHit);
      item.style.display = show ? '' : 'none';
      if (show && kids) kids.classList.remove('collapsed');
    }
  }

  // ======== 剖切 ========
  function resetClipUI() {
    clipMode = 'off'; $('clipMode').value = 'off';
    $('clipPlaneCtrl').style.display = 'none';
    $('clipBoxCtrl').style.display = 'none';
    if (bounds) {
      ['x', 'y', 'z'].forEach(function (ax) {
        var lo = bounds.min[ax], hi = bounds.max[ax];
        ['min', 'max'].forEach(function (end) {
          var el = $('box' + ax.toUpperCase() + end);
          el.min = 0; el.max = 1; el.step = 0.001;
          el.value = (end === 'min') ? 0 : 1;
        });
      });
    }
    clipPlanes = [];
    applyClipToMaterials();
    removeClipHelper();
  }

  function applyClipToMaterials() {
    if (!currentModel) return;
    currentModel.traverse(function (o) {
      if (o.isMesh) {
        var m = Array.isArray(o.material) ? o.material : [o.material];
        m.forEach(function (mm) { if (mm) { mm.clippingPlanes = clipPlanes; mm.clipShadows = true; } });
      }
    });
    invalidateShadows();
  }

  function axisCoord(val, ax) { var lo = bounds.min[ax], hi = bounds.max[ax]; return lo + val * (hi - lo); }

  function updateClip() {
    clipMode = $('clipMode').value;
    $('clipPlaneCtrl').style.display = (clipMode === 'plane') ? '' : 'none';
    $('clipBoxCtrl').style.display = (clipMode === 'box') ? '' : 'none';
    removeClipHelper();
    if (clipMode === 'off') { clipPlanes = []; applyClipToMaterials(); return; }

    clipPlanes = [];
    if (clipMode === 'plane') {
      var ax = $('clipAxis').value;
      var p = axisCoord(parseFloat($('clipPos').value) / 100, ax);
      var flip = $('clipFlip').checked;
      var n = ax === 'x' ? new THREE.Vector3(1, 0, 0) : ax === 'y' ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1);
      // 默认保留 normal 指向的一侧（n·p+constant >=0）
      var plane = new THREE.Plane(n.clone().multiplyScalar(flip ? 1 : -1), flip ? -p : p);
      clipPlanes.push(plane);
      var helper = makeClipPlaneHelper(plane, modelMaxDim * 1.2, 0xffb454);
      scene.add(helper); clipHelper = helper;
    } else if (clipMode === 'box') {
      var axes = ['x', 'y', 'z'];
      axes.forEach(function (ax) {
        var lo = axisCoord(parseFloat($('box' + ax.toUpperCase() + 'min').value), ax);
        var hi = axisCoord(parseFloat($('box' + ax.toUpperCase() + 'max').value), ax);
        if (lo <= hi) {
          clipPlanes.push(new THREE.Plane(new THREE.Vector3(1, 0, 0), -lo));   // x>=lo
          clipPlanes.push(new THREE.Plane(new THREE.Vector3(-1, 0, 0), hi));   // x<=hi
        }
        if (ax === 'y') {
          clipPlanes.push(new THREE.Plane(new THREE.Vector3(0, 1, 0), -lo));
          clipPlanes.push(new THREE.Plane(new THREE.Vector3(0, -1, 0), hi));
        }
        if (ax === 'z') {
          clipPlanes.push(new THREE.Plane(new THREE.Vector3(0, 0, 1), -lo));
          clipPlanes.push(new THREE.Plane(new THREE.Vector3(0, 0, -1), hi));
        }
      });
      var box = new THREE.Box3(
        new THREE.Vector3(
          axisCoord(parseFloat($('boxXmin').value), 'x'),
          axisCoord(parseFloat($('boxYmin').value), 'y'),
          axisCoord(parseFloat($('boxZmin').value), 'z')),
        new THREE.Vector3(
          axisCoord(parseFloat($('boxXmax').value), 'x'),
          axisCoord(parseFloat($('boxYmax').value), 'y'),
          axisCoord(parseFloat($('boxZmax').value), 'z')));
      var h = new THREE.Box3Helper(box, 0xffb454); scene.add(h); clipHelper = h;
    }
    applyClipToMaterials();
  }

  function removeClipHelper() {
    if (clipHelper) {
      scene.remove(clipHelper);
      clipHelper.traverse(function (o) { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); });
      clipHelper = null;
    }
  }

  // 纯本地实现的剖切平面可视化（避免依赖 examples 的 PlaneHelper）
  function makeClipPlaneHelper(plane, size, color) {
    var geo = new THREE.PlaneGeometry(size, size);
    var mat = new THREE.MeshBasicMaterial({ color: color, transparent: true, opacity: 0.16, side: THREE.DoubleSide, depthWrite: false });
    var mesh = new THREE.Mesh(geo, mat);
    var q = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), plane.normal.clone().normalize());
    mesh.quaternion.copy(q);
    mesh.position.copy(plane.coplanarPoint(new THREE.Vector3()));
    var edges = new THREE.LineSegments(new THREE.EdgesGeometry(geo), new THREE.LineBasicMaterial({ color: color, depthTest: false }));
    edges.quaternion.copy(q); edges.position.copy(mesh.position);
    var g = new THREE.Group(); g.add(mesh); g.add(edges); g.renderOrder = 998;
    return g;
  }

  // ======== 选择与属性 ========
  function setMode(m) {
    measureMode = (m === 'measure');
    $('modeSelect').classList.toggle('active', !measureMode);
    $('modeMeasure').classList.toggle('active', measureMode);
    $('measureHint').style.display = measureMode ? 'block' : 'none';
    $('canvas3d').style.cursor = measureMode ? 'crosshair' : 'default';
  }

  function isVisibleChain(o) {
    while (o) { if (o.visible === false) return false; o = o.parent; }
    return true;
  }

  // ======== v3.39.1：拾取候选（与渲染可见性一致 + 同位置点击穿透/循环）========
  // 旧逻辑直接取 Raycaster 第一个命中，存在三类「点不中/点错」：
  //   1) 透明玻璃（玻璃/玻璃幕墙 opacity 0.1~0.3）挡在可见实体前，首命中玻璃；
  //   2) 严格共面异材质（如墙 7708687 与柱 7639465）射线距离完全相等，命中顺序按
  //      节点遍历顺序，可能选中被深度优先层压在后面的墙，而不是屏幕上看到的柱；
  //   3) 剖切面裁掉的前方构件仍参与拾取；X 光/透视模式外壳挡住内部构件。
  // 现改为返回按「渲染有效深度 = 距离 + polygonOffset 偏移」排序的候选：
  //   - 透明构件（含透视模式被幽灵化的材质）不作遮挡，可穿过；
  //   - 首个不透明命中之后截断（正常模式下看不到内部被墙包住的构件，不参与循环）；
  //   - 同一 element_id 的拆分子节点合并为一个候选（避免同构件多节点占多个序号）；
  //   - 同一位置 1.8s 内再次点击，在候选列表中循环切换，任何被遮挡/重叠构件都可选中。
  function meshIsSeeThrough(o) {
    if (!o || !o.material) return false;
    var ms = Array.isArray(o.material) ? o.material : [o.material];
    for (var i = 0; i < ms.length; i++) {
      var m = ms[i]; if (!m) continue;
      if (m.userData && m.userData._ghosted) return true;          // X 光透视幽灵壳
      if (m.transparent && m.opacity < 0.98) return true;          // 玻璃/半透明材质
    }
    return false;
  }
  function hitClippedByPlanes(hit) {
    if (!clipPlanes || !clipPlanes.length) return false;
    for (var i = 0; i < clipPlanes.length; i++) {
      if (clipPlanes[i].distanceToPoint(hit.point) < -1e-5) return true;
    }
    return false;
  }
  function pickScore(hit) {
    var d = hit.distance;
    var units = (hit.object && hit.object.userData && hit.object.userData.depthBiasUnits) || 0;
    if (!units) return d;
    // polygonOffset units 换算成世界距离：1 ULP(window depth) ≈ d²/(near × 2^24)
    var near = Math.max(camera.near || 0.01, 1e-4);
    return d + units * (d * d) / (near * 16777216);
  }
  function getPickCandidates(e) {
    if (!currentModel) return [];
    var rect = e.currentTarget.getBoundingClientRect();
    mouse.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
    mouse.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
    raycaster.setFromCamera(mouse, camera);
    var hits = raycaster.intersectObject(currentModel, true);
    var arr = [];
    for (var i = 0; i < hits.length; i++) {
      var h = hits[i];
      if (!isVisibleChain(h.object)) continue;
      if (hitClippedByPlanes(h)) continue;
      var comp = pickComponentOf(h.object);
      arr.push({ hit: h, score: pickScore(h), see: meshIsSeeThrough(h.object),
                 eid: String((h.object.userData && h.object.userData.element_id) || comp.uuid) });
    }
    arr.sort(function (a, b) { return a.score - b.score; });
    var out = [], seen = {};
    for (var j = 0; j < arr.length; j++) {
      var it = arr[j];
      if (seen[it.eid]) {
        // 同一构件的其他子节点：仍可能是不透明遮挡物，已记录过则可跳过；
        // 若是透明层继续往后找；若当前这道是首个不透明层，循环已在下方终止。
        if (!it.see && out.length) break;
        continue;
      }
      seen[it.eid] = 1;
      out.push(it.hit);
      if (!it.see) break;   // 首个不透明命中为可见表面，之后的被遮挡不再参与
    }
    return out;
  }
  function getIntersect(e) {
    var cands = getPickCandidates(e);
    return cands.length ? cands[0] : null;
  }

  function selectObject(obj) {
    selectedObject = obj;
    if (!obj) {
      if (selectionHelper) { scene.remove(selectionHelper); selectionHelper.geometry.dispose(); selectionHelper = null; }
      if (selectedRow) { selectedRow.classList.remove('selected'); selectedRow = null; }
      showProperties(null);
      return;
    }
    var box = new THREE.Box3().setFromObject(obj);
    if (selectionHelper) { scene.remove(selectionHelper); selectionHelper.geometry.dispose(); selectionHelper = null; }
    if (!box.isEmpty()) { selectionHelper = new THREE.Box3Helper(box, 0x3ecf8e); scene.add(selectionHelper); }
    showProperties(obj);
    // 高亮树中对应行（校验 treeId 属于当前树节点，避免旧页签 treeId 撞号错选）
    if (selectedRow) { selectedRow.classList.remove('selected'); selectedRow = null; }
    var row = treeRowForObject(obj);
    var id = obj.userData && obj.userData.treeId;
    if (row) { row.classList.add('selected'); selectedRow = row; row.scrollIntoView({ block: 'nearest' }); }
    else if (id) { /* 行未建（项目浏览器未展开）交由 revealInFamilyTree 处理 */ }
  }

  // Revit 属性面板标准分组映射：字段 -> 所属分组（一个字段可属多个组，如"系统类型"同时在文字/机械）
  var REVIT_SECTIONS = {
    '约束': ['标高', '标高名称', '标高ID', '标高中的高程', '结构面标高', '偏移'],
    '图形': ['使用注释比例', '可见性', '文字', '符号'],
    '文字': ['专业', '系统类型', '楼层', '距建筑完成面', '从属系统', '套管类型', '套管改动说明', '备注', '查找表名称'],
    '材质和装饰': ['材质类型', '整体材质', '管件材质', '卡箍材质', '材质'],
    '尺寸标注': ['公称直径', '公称半径', '角度', '角度参照', '管件外径', '管件外半径',
              '卡箍长度', '卡箍外径', '卡箍总宽度', '中心至端面', '中心到端点距离',
              '延伸长度', '端点水平坐标', '端点竖直坐标', '尺寸', '长度', '宽度', '高度'],
    '机械': ['压力等级', '介质温度', '系统分类', '系统类型', '系统名称', '系统缩写',
            '损失方法', '重要路径', '压降', '工作压力', '流量', '连接方式', '国标编码'],
    '机械-流量': ['压降', '流量', '重要路径'],
    '标识数据': ['ElementId', '类别标识', '类别ID', '类别名称', '族名称', '类型名称', '类型ID',
              '标高归属方式', 'Revit版本', 'GlobalIdSource', 'Triangles', 'Disposition',
              '标记', '注释', '图像', '创建的阶段', '拆除的阶段', '阶段化']
  };
  // v3.30.6：前三组固定为 文字 → 尺寸标注 → 机械，其余保持原有相对顺序
  var REVIT_SECTION_ORDER = ['文字', '尺寸标注', '机械', '约束', '图形', '材质和装饰', '机械-流量', '标识数据', '其他', '可见性'];

  // 加载自定义字段分组配置（v3.5.10）：Revit 可灵活加字段，用 field_groups.json 登记归属
  function loadFieldGroupsConfig() {
    getJson('field_groups.json', function (cfg) {
      if (!cfg || !cfg['字段分组']) return;
      Object.keys(cfg['字段分组']).forEach(function (field) {
        if (field.charAt(0) === '_') return;
        var sec = cfg['字段分组'][field];
        if (!sec) return;
        if (REVIT_SECTION_ORDER.indexOf(sec) < 0) {
          // 新分组：插到"其他"之前
          var idx = REVIT_SECTION_ORDER.indexOf('其他');
          REVIT_SECTION_ORDER.splice(idx < 0 ? REVIT_SECTION_ORDER.length : idx, 0, sec);
          REVIT_SECTIONS[sec] = [];
        }
        if (REVIT_SECTIONS[sec].indexOf(field) < 0) REVIT_SECTIONS[sec].push(field);
      });
    });
  }

  // 把扁平/分组字段，按 Revit 标准分组重排（同名字段可在多个组出现）
  function groupByRevitSection(flatFields) {
    var out = {};
    REVIT_SECTION_ORDER.forEach(function (s) { out[s] = {}; });
    var keys = Object.keys(flatFields || {});
    keys.forEach(function (k) {
      var placed = false;
      REVIT_SECTION_ORDER.forEach(function (sec) {
        if (sec === '其他') return;
        var kws = REVIT_SECTIONS[sec] || [];
        for (var i = 0; i < kws.length; i++) {
          if (k === kws[i] || k.indexOf(kws[i]) >= 0) {
            out[sec][k] = flatFields[k]; placed = true; break;
          }
        }
      });
      if (!placed) out['其他'][k] = flatFields[k];
    });
    return out;
  }

  function showProperties(obj) {
    if (!obj) {
      $('propPanel').innerHTML = '<div class="prop-empty">在模型上点击构件查看属性</div>';
      if ($('fullPropsBtn')) $('fullPropsBtn').disabled = true;
      return;
    }
    var p = [];
    p.push(['名称', obj.name || '（未命名）']);
    p.push(['类型', obj.type + (obj.isMesh ? '' : '')]);
    var tris = 0, verts = 0, mats = 0, texs = 0;
    var matsArr = [];
    if (obj.isMesh) {
      var g = obj.geometry;
      if (g) {
        if (g.index) tris = g.index.count / 3;
        else if (g.attributes && g.attributes.position) tris = g.attributes.position.count / 3;
        if (g.attributes && g.attributes.position) verts = g.attributes.position.count;
      }
      var m = Array.isArray(obj.material) ? obj.material : [obj.material];
      matsArr = m;
      m.forEach(function (mm) {
        if (mm) {
          mats++;
          ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'aoMap', 'emissiveMap', 'alphaMap'].forEach(function (k) { if (mm[k]) texs++; });
        }
      });
    }
    var box = new THREE.Box3().setFromObject(obj);
    var size = box.getSize(new THREE.Vector3());
    function hex(c) { return c ? ('#' + c.getHexString()) : '-'; }
    var html = '<div class="prop-section">节点</div>';
    p.forEach(function (kv) { html += propRow(kv[0], kv[1]); });
    if (obj.isMesh) {
      html += '<div class="prop-section">几何</div>';
      html += propRow('顶点数', verts.toLocaleString());
      html += propRow('三角面数', Math.round(tris).toLocaleString());
      var sv = size.x.toFixed(3) + ' × ' + size.y.toFixed(3) + ' × ' + size.z.toFixed(3);
      html += propRow('包围盒尺寸', sv);
      html += '<div class="prop-section">材质（' + mats + '）</div>';
      matsArr.forEach(function (mm, i) {
        if (!mm) return;
        html += propRow('材质 ' + (i + 1), mm.name || '（未命名）');
        if (mm.color) html += propRow('　基础色', hex(mm.color));
        if (mm.metalness !== undefined) html += propRow('　金属度', mm.metalness.toFixed(2));
        if (mm.roughness !== undefined) html += propRow('　粗糙度', mm.roughness.toFixed(2));
        html += propRow('　透明', mm.transparent ? '是' : '否');
        html += propRow('　贴图数', countMaps(mm));
      });
    } else {
      var childCount = 0; obj.traverse(function (o) { if (o.isMesh) childCount++; });
      html += propRow('包含网格', childCount);
    }
    // BIM 属性（转换时从 Revit 元素表注入；中文键与英文原键同时保留）
    var ud = obj.userData || {};
    // 分组属性（v3.5.6）：按 Revit 标准分组（约束/图形/文字/机械/…）展示，
    // 同名字段（如"系统类型"）在文字组和机械组分别显示。
    var grouped = ud.revit_properties_grouped || null;
    var nativeGrouped = null;
    if (grouped && Object.keys(grouped).length) {
      // v3.5.11：GLB 已带 Revit 原生分组（m_groupElemId）——直接用，不再按字段名猜测
      var gkeys = Object.keys(grouped);
      var isNative = gkeys.some(function (g) { return REVIT_SECTION_ORDER.indexOf(g) >= 0 && g !== '其他'; });
      if (isNative) nativeGrouped = grouped;
    }
    var flatForSections = null;
    if (!nativeGrouped) {
      // 旧模型：无原生分组，按字段名映射（含 field_groups.json 配置）
      if (grouped && Object.keys(grouped).length) {
        flatForSections = {};
        Object.keys(grouped).forEach(function (g) {
          var f = grouped[g] || {};
          Object.keys(f).forEach(function (k) { flatForSections[k] = f[k]; });
        });
      } else if (ud.revit_properties_zh && Object.keys(ud.revit_properties_zh).length) {
        flatForSections = ud.revit_properties_zh;
      }
    }
    if (nativeGrouped || flatForSections) {
      var bySection = nativeGrouped || groupByRevitSection(flatForSections);
      var shownFields = 0;
      Object.keys(bySection).forEach(function (sec) { shownFields += Object.keys(bySection[sec] || {}).length; });
      html += '<div class="prop-section">BIM 属性 · Revit 分组（' + shownFields + '）</div>';
      var allSections = REVIT_SECTION_ORDER.slice();
      Object.keys(bySection).forEach(function (sec) { if (allSections.indexOf(sec) < 0) allSections.push(sec); });
      allSections.forEach(function (sec) {
        var fields = bySection[sec] || {};
        var keys = Object.keys(fields);
        if (!keys.length) return;
        html += '<div class="prop-group">' + sec + '（' + keys.length + '）</div>';
        keys.forEach(function (k) { html += propRow(k, pmFieldVal(k, fields[k])); });
      });
    } else {
      var bim = ud.revit_properties_zh || ud.revit_properties || null;
      if (bim) {
        var useZh = !!window.__bimPropsZh;
        var src = useZh ? bim : (ud.revit_properties || bim);
        var bkeys = Object.keys(src);
        html += '<div class="prop-section">BIM 属性（' + bkeys.length + '）' +
          '<button class="bim-toggle" id="bimToggle">' +
          (useZh ? '中文字段名' : '英文原字段名') + '</button></div>';
        // 系统三字段置顶（属性完整优先展示）
        var sysKeys = useZh
          ? ['系统名称', '系统类型', '系统分类']
          : ['System Name', 'System Type', 'System Classification'];
        var shown = {};
        sysKeys.forEach(function (k) {
          if (src[k] !== undefined && src[k] !== '') { html += propRow(k, pmVal(src[k])); shown[k] = 1; }
        });
        var rest = bkeys.filter(function (k) { return !shown[k]; });
        rest.slice(0, 12 - Object.keys(shown).length).forEach(function (k) {
          html += propRow(k, pmVal(src[k]));
        });
        if (bkeys.length > 12) html += propRow('…', bkeys.length + ' 项，点下方按钮查看全部');
      }
    }
    html += propRow('可见', obj.visible ? '是' : '否');
    // 构件颜色覆盖：还原 Revit 视图着色（如按系统给风管上色）
    var oeid = String((obj.userData && obj.userData.element_id) || '');
    if (!oeid && /^element_(\d+)$/.test(obj.name || '')) oeid = RegExp.$1;
    if (oeid) {
      // 显示该构件所属 MEP 系统组（若有）
      var grp = null;
      if (window.__systemGroups) {
        for (var gi = 0; gi < window.__systemGroups.length; gi++) {
          if ((window.__systemGroups[gi].members || []).indexOf(oeid) >= 0) {
            grp = window.__systemGroups[gi]; break;
          }
        }
      }
      if (grp) html += propRow('MEP 系统组', grp.name + '（' + grp.size + ' 个构件）');
      var mepSysName = (obj.userData && obj.userData.mep_system) || '';
      if (mepSysName) html += propRow('系统名称', mepSysName);
      html += '<div class="prop-section">构件颜色</div>';
      html += '<div class="color-override-row" data-eid="' + oeid + '">' +
        '<input type="color" class="color-override-input" value="' +
        (colorOverrides[oeid] || '#8a8f98') + '" title="给该构件指定显示色">' +
        '<button class="color-override-set">应用</button>' +
        '<button class="color-override-clear">清除</button></div>';
    }
    $('propPanel').innerHTML = html;
    if ($('fullPropsBtn')) $('fullPropsBtn').disabled = false;
    function propRow(k, v) { return '<div class="prop-row"><span class="prop-k">' + k + '</span><span class="prop-v">' + v + '</span></div>'; }
  }

  function countMaps(mm) {
    var n = 0;
    ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'aoMap', 'emissiveMap', 'alphaMap', 'emissiveMap', 'bumpMap', 'displacementMap'].forEach(function (k) { if (mm[k]) n++; });
    return n;
  }

  // ======== 构件完整属性 ========
  var fullPropsData = null, pmTab = 'basic';

  // 把 THREE 对象 / 循环引用安全转成可序列化的普通值
  function pmPlain(v, seen, depth) {
    if (v === undefined) return undefined;
    if (v === null) return null;
    depth = depth || 0;
    if (depth > 10) return '[层级过深]';
    if (typeof v === 'number' || typeof v === 'string' || typeof v === 'boolean') return v;
    if (typeof v === 'function') return '[Function]';
    seen = seen || [];
    if (seen.indexOf(v) !== -1) return '[循环引用]';
    if (v.isColor) return '#' + v.getHexString();
    if (v.isVector2 || v.isVector3 || v.isVector4) {
      var a = [v.x, v.y];
      if (v.z !== undefined) a.push(v.z);
      if (v.w !== undefined) a.push(v.w);
      return a;
    }
    if (v.isQuaternion) return { x: v.x, y: v.y, z: v.z, w: v.w };
    if (v.isEuler) return { x: v.x, y: v.y, z: v.z, order: v.order };
    if (v.isMatrix3 || v.isMatrix4) return Array.prototype.slice.call(v.elements);
    if (v.isTexture) {
      var im = v.image || {};
      return {
        uuid: v.uuid, name: v.name || '',
        image: (im.width ? { width: im.width, height: im.height } : (im.video ? 'video' : (im.data ? 'compressed' : 'unknown'))),
        format: v.format, encoding: v.encoding,
        wrapS: v.wrapS, wrapT: v.wrapT, flipY: v.flipY
      };
    }
    if (v.isBufferGeometry) return { uuid: v.uuid, type: v.type, attributes: Object.keys(v.attributes || {}) };
    if (v.isMaterial) return { uuid: v.uuid, type: v.type, name: v.name || '' };
    if (v.isObject3D) return { uuid: v.uuid, type: v.type, name: v.name || '' };
    if (ArrayBuffer.isView(v)) return { type: v.constructor.name, length: v.length, byteLength: v.byteLength };
    if (v instanceof ArrayBuffer) return { type: 'ArrayBuffer', byteLength: v.byteLength };
    if (Array.isArray(v)) {
      var outArr = [];
      for (var i = 0; i < v.length && i < 200; i++) outArr.push(pmPlain(v[i], seen.concat([v]), depth + 1));
      if (v.length > 200) outArr.push('… 其余 ' + (v.length - 200) + ' 项已省略');
      return outArr;
    }
    if (typeof v === 'object') {
      var out = {}, keys = Object.keys(v);
      for (var k = 0; k < keys.length; k++) {
        var key = keys[k];
        if (key === 'parent' || key === 'children' || key === 'source' || key === 'target') continue;
        out[key] = pmPlain(v[key], seen.concat([v]), depth + 1);
      }
      return out;
    }
    return String(v);
  }

  function pmTextureInfo(tex) {
    if (!tex) return null;
    var im = tex.image || {};
    return {
      uuid: tex.uuid,
      size: im.width ? (im.width + ' × ' + im.height) : '（压缩/视频纹理）',
      format: tex.format, encoding: tex.encoding,
      wrapS: tex.wrapS, wrapT: tex.wrapT, flipY: tex.flipY
    };
  }

  function collectFullProps(obj) {
    var d = { basic: {}, transform: {}, geometry: {}, material: [], bim: {}, bimGrouped: null, extras: {}, raw: {} };
    var useZh = window.__bimPropsZh !== false;
    var bimProps = (obj.userData &&
      (useZh ? (obj.userData.revit_properties_zh || obj.userData.revit_properties)
             : (obj.userData.revit_properties || obj.userData.revit_properties_zh))) || {};
    d.bim = pmPlain(bimProps);
    // 分组属性（v3.5.5）：保留 IFC Revit_* 参数集的分组结构
    d.bimGrouped = (obj.userData && obj.userData.revit_properties_grouped) || null;
    var pathArr = [], p = obj;
    while (p) { pathArr.unshift(p.name || p.type); p = p.parent; }
    d.basic = {
      '名称': obj.name || '（未命名）',
      'UUID': obj.uuid,
      '对象类型': obj.type,
      '可见': obj.visible ? '是' : '否',
      '父节点': obj.parent ? (obj.parent.name || obj.parent.type) : '（无）',
      '子节点数': obj.children ? obj.children.length : 0,
      '完整路径': pathArr.join(' / '),
      '树 ID': obj.userData.treeId || '—'
    };
    var rot = obj.rotation || { x: 0, y: 0, z: 0, order: 'XYZ' };
    d.transform = {
      '位置 (局部)': pmPlain(obj.position),
      '旋转 欧拉(弧度)': { x: +rot.x.toFixed(6), y: +rot.y.toFixed(6), z: +rot.z.toFixed(6), order: rot.order },
      '四元数': obj.quaternion ? pmPlain(obj.quaternion) : null,
      '缩放': pmPlain(obj.scale),
      '局部矩阵 Matrix4': pmPlain(obj.matrix),
      '世界矩阵 Matrix4': pmPlain(obj.matrixWorld),
      '矩阵自动更新': obj.matrixAutoUpdate ? '是' : '否',
      '渲染顺序 renderOrder': obj.renderOrder,
      'frustumCulled': obj.frustumCulled
    };
    var box = new THREE.Box3().setFromObject(obj);
    if (!box.isEmpty()) {
      var sz = box.getSize(new THREE.Vector3()), ct = box.getCenter(new THREE.Vector3());
      d.transform['世界包围盒 min'] = pmPlain(box.min);
      d.transform['世界包围盒 max'] = pmPlain(box.max);
      d.transform['世界包围盒 中心'] = pmPlain(ct);
      d.transform['世界包围盒 尺寸'] = pmPlain(sz);
    }
    if (obj.isMesh) {
      var g = obj.geometry || {};
      var attr = {};
      Object.keys(g.attributes || {}).forEach(function (k) {
        var a = g.attributes[k];
        attr[k] = {
          itemSize: a.itemSize, count: a.count, normalized: a.normalized,
          arrayType: a.array ? a.array.constructor.name : '?',
          byteLength: a.array ? a.array.byteLength : 0,
          gpuType: a.gpuType
        };
      });
      var idx = g.index;
      d.geometry = {
        '顶点数': g.attributes && g.attributes.position ? g.attributes.position.count : 0,
        '三角面数': idx ? Math.round(idx.count / 3) : (g.attributes && g.attributes.position ? Math.round(g.attributes.position.count / 3) : 0),
        '索引数': idx ? idx.count : 0,
        '几何 UUID': g.uuid || '—',
        '属性列表 (POSITION/NORMAL/UV/COLOR…)': attr,
        'drawRange': g.drawRange ? { start: g.drawRange.start, count: String(g.drawRange.count) } : null,
        'groups': g.groups ? pmPlain(g.groups) : [],
        'morph 目标': g.morphAttributes ? Object.keys(g.morphAttributes) : [],
        'boundingBox': g.boundingBox ? { min: pmPlain(g.boundingBox.min), max: pmPlain(g.boundingBox.max) } : '（未计算）',
        'boundingSphere': g.boundingSphere ? { center: pmPlain(g.boundingSphere.center), radius: g.boundingSphere.radius } : '（未计算）'
      };
      var mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      mats.forEach(function (mm, i) {
        if (!mm) return;
        var tex = {};
        ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'aoMap', 'emissiveMap', 'alphaMap', 'bumpMap', 'displacementMap', 'lightMap', 'envMap'].forEach(function (k) {
          if (mm[k]) tex[k] = pmTextureInfo(mm[k]);
        });
        d.material.push({
          '序号': i + 1,
          '名称': mm.name || '（未命名）',
          '类型': mm.type,
          'UUID': mm.uuid,
          '基础色 color': mm.color ? pmPlain(mm.color) : '—',
          '自发光 emissive': mm.emissive ? pmPlain(mm.emissive) : '—',
          '自发光强度': mm.emissiveIntensity,
          '金属度 metalness': mm.metalness,
          '粗糙度 roughness': mm.roughness,
          '不透明度 opacity': mm.opacity,
          'transparent': mm.transparent,
          'alphaTest': mm.alphaTest,
          'side': mm.side,
          'depthTest / depthWrite': mm.depthTest + ' / ' + mm.depthWrite,
          'blending': mm.blending,
          'flatShading': mm.flatShading,
          'wireframe': mm.wireframe,
          'vertexColors': mm.vertexColors,
          '贴图': tex,
          'userData': pmPlain(mm.userData || {}),
          'defines': mm.defines || '—'
        });
      });
    } else {
      var meshCount = 0; obj.traverse(function (o) { if (o.isMesh) meshCount++; });
      d.geometry = { '包含网格数': meshCount, '说明': '该节点非网格，展开子网格查看几何详情' };
    }
    d.extras = pmPlain(obj.userData || {});
    d.extras['__说明__'] = 'userData 即 glTF extras（模型自带 BIM 属性）；其中 treeId / cbxVisible / dimFloor / dimDisc / dimLevel 为本预览工具附加。';
    d.raw = { 基本信息: d.basic, BIM属性: d.bim, 变换: d.transform,
              几何: d.geometry, 材质: d.material, 扩展属性: d.extras };
    return d;
  }

  function pmVal(v) {
    if (v === undefined || v === null) return '—';
    if (typeof v === 'object') { try { return JSON.stringify(v, null, 2); } catch (e) { return String(v); } }
    return String(v);
  }

  // 数值单位换算（v3.5.7）：引擎导出的是 Revit 内部单位——
  // 长度类=英尺(×304.8→mm)、角度=弧度(×180/π→度)、面积=ft²(×0.092903→m²)。
  // 按字段名识别，只对纯数字值转换；已带单位后缀的字符串不重复处理。
  var UNIT_ANGLE_KEYS = ['角度', '角度参照', 'Angle', 'Angle Reference', '旋转角度'];
  var UNIT_AREA_KEYS = ['面积 (m²)', '净表面积 (m²)', 'Area (m²)', 'NetSurfaceArea (m²)', '表面积'];
  var UNIT_MM_HINT = ['直径', '半径', '长度', '宽度', '高度', '外径', '内径', '厚度', '偏移', '端面', '端点', '距离',
                      '卡箍', '公称', '管件', '套管', '法兰', '延伸', '中心至', '中心到', '尺寸', '间距', '深度',
                      'Diameter', 'Radius', 'Length', 'Width', 'Height', 'Thickness', 'Offset', 'Distance'];
  function pmFieldVal(key, v) {
    if (v === undefined || v === null) return '—';
    if (typeof v === 'object') return pmVal(v);
    var s = String(v).trim();
    // v3.30.5：转码层已把公制值与单位写进 GLB extras，前端不再二次换算。
    // 仅对明确标记的旧版（无 asset.extras.author 的早期 GLB）保留历史兼容。
    if (window.__bimLegacyUnits !== true) return s;
    // 已是"123 mm / 90° / xx m²"形式，原样显示
    if (/(mm|cm|m²|°|度|%)$/.test(s)) return s;
    var num = parseFloat(s);
    if (!isFinite(num) || !/^-?\d+(\.\d+)?$/.test(s)) return s;
    // 角度：弧度 → 度
    for (var i = 0; i < UNIT_ANGLE_KEYS.length; i++) {
      if (key === UNIT_ANGLE_KEYS[i] || key.indexOf(UNIT_ANGLE_KEYS[i]) >= 0) {
        return (Math.round(num * 180 / Math.PI * 100) / 100) + '°';
      }
    }
    // 面积：ft² → m²
    for (var j = 0; j < UNIT_AREA_KEYS.length; j++) {
      if (key === UNIT_AREA_KEYS[j]) return (Math.round(num * 0.092903 * 1000) / 1000) + ' m²';
    }
    // 长度：英尺 → mm（按字段关键词识别）
    for (var k = 0; k < UNIT_MM_HINT.length; k++) {
      if (key.indexOf(UNIT_MM_HINT[k]) >= 0) {
        return (Math.round(num * 304.8 * 10) / 10) + ' mm';
      }
    }
    return s;
  }

  function renderFullProps() {
    if (!fullPropsData) return;
    var body = $('pmBody');
    if (!body) return;
    if (pmTab === 'json') {
      var txt = JSON.stringify(fullPropsData.raw, null, 2);
      body.innerHTML = '<pre class="pm-json"></pre>';
      body.firstChild.textContent = txt;
      return;
    }
    var src = fullPropsData[pmTab] || {};
    var html = '';
    if (pmTab === 'material') {
      if (!src.length) html = '<div class="pm-empty">无材质</div>';
      else src.forEach(function (m, i) {
        html += '<div class="pm-sec">材质 ' + (i + 1) + '：' + (m['名称'] || '') + '</div><div class="pm-kv">';
        Object.keys(m).forEach(function (k) { html += '<div class="k">' + k + '</div><div class="v">' + pmVal(m[k]) + '</div>'; });
        html += '</div>';
      });
    } else if (pmTab === 'bim' && fullPropsData.bimGrouped) {
      // BIM 属性按 Revit 标准分组展示（同名字段在不同组分别列出）
      var flatAll = {};
      Object.keys(fullPropsData.bimGrouped).forEach(function (g) {
        var f = fullPropsData.bimGrouped[g] || {};
        Object.keys(f).forEach(function (k) { flatAll[k] = f[k]; });
      });
      Object.keys(src).forEach(function (k) { if (flatAll[k] === undefined) flatAll[k] = src[k]; });
      var bySec = groupByRevitSection(flatAll);
      REVIT_SECTION_ORDER.forEach(function (sec) {
        var fields = bySec[sec] || {}, ks = Object.keys(fields);
        if (!ks.length) return;
        html += '<div class="pm-sec">' + sec + '（' + ks.length + '）</div><div class="pm-kv">';
        ks.forEach(function (k) { html += '<div class="k">' + k + '</div><div class="v">' + pmFieldVal(k, fields[k]) + '</div>'; });
        html += '</div>';
      });
    } else {
      var keys = Object.keys(src);
      if (!keys.length) html = '<div class="pm-empty">无数据</div>';
      else {
        html = '<div class="pm-kv">';
        keys.forEach(function (k) { html += '<div class="k">' + k + '</div><div class="v">' + pmVal(src[k]) + '</div>'; });
        html += '</div>';
      }
    }
    body.innerHTML = html;
  }

  function openFullProps() {
    if (!selectedObject) { setStatus('请先选中一个构件'); return; }
    fullPropsData = collectFullProps(selectedObject);
    $('pmTitle').textContent = '构件完整属性 · ' + (selectedObject.name || selectedObject.type);
    pmTab = 'basic';
    Array.prototype.forEach.call($('pmTabs').querySelectorAll('.pm-tab'), function (b) { b.classList.toggle('active', b.dataset.tab === pmTab); });
    renderFullProps();
    $('pmMask').classList.add('open');
  }

  function closeFullProps() {
    if ($('pmMask')) $('pmMask').classList.remove('open');
  }

  function pmJSONText() {
    return fullPropsData ? JSON.stringify(fullPropsData.raw, null, 2) : '';
  }

  function isolateSelected() {
    if (!selectedObject || !currentModel) return;
    var keep = {};
    (function collect(o) { keep[o.uuid] = true; if (o === selectedObject) { o.traverse(function (d) { keep[d.uuid] = true; }); } })(currentModel);
    // 祖先链
    var p = selectedObject.parent;
    while (p) { keep[p.uuid] = true; p = p.parent; }
    treeForEachNode(function (o) { o.userData.cbxVisible = !!keep[o.uuid]; });
    applyVisibility();
    refreshTreeChecks();
    isolateActive = true;
    setStatus('已隔离：' + (selectedObject.name || '选中构件'));
  }

  function showAll() {
    treeForEachNode(function (o) { o.userData.cbxVisible = true; });
    applyVisibility();
    refreshTreeChecks();
    isolateActive = false;
    setStatus('已显示全部构件');
  }

  // ======== 测量 ========
  function addMeasurePoint(pt) {
    measurePoints.push(pt.clone());
    if (measurePoints.length === 2) {
      var a = measurePoints[0], b = measurePoints[1];
      var dist = a.distanceTo(b);
      var geo = new THREE.BufferGeometry().setFromPoints([a, b]);
      var line = new THREE.Line(geo, new THREE.LineBasicMaterial({ color: 0x4f9dff, depthTest: false }));
      line.renderOrder = 999;
      scene.add(line);
      var label = document.createElement('div'); label.className = 'measure-label';
      label.textContent = dist.toFixed(3);
      $('labels').appendChild(label);
      measurements.push({ a: a, b: b, line: line, label: label, mid: a.clone().add(b).multiplyScalar(0.5) });
      measurePoints = [];
      setStatus('测量：' + dist.toFixed(3) + '（单位：模型单位）');
    } else {
      setStatus('测量：已选起点，点击第二点');
    }
  }

  function clearMeasurements() {
    measurements.forEach(function (m) {
      scene.remove(m.line); m.line.geometry.dispose(); m.line.material.dispose();
      if (m.label && m.label.parentNode) m.label.parentNode.removeChild(m.label);
    });
    measurements = []; measurePoints = [];
  }

  function updateLabels() {
    var w = $('viewport').clientWidth, h = $('viewport').clientHeight;
    measurements.forEach(function (m) {
      var v = m.mid.clone().project(camera);
      if (v.z > 1) { m.label.style.display = 'none'; return; }
      m.label.style.display = 'block';
      m.label.style.left = ((v.x * 0.5 + 0.5) * w) + 'px';
      m.label.style.top = ((-v.y * 0.5 + 0.5) * h) + 'px';
    });
  }

  // ======== 分解与透视 ========
  function buildExplodeTargets() {
    explodeTargets = []; explodeSpread = modelMaxDim * 0.6;
    if (!currentModel) return;
    currentModel.traverse(function (o) {
      if (o.isMesh) {
        var box = new THREE.Box3().setFromObject(o);
        var c = box.getCenter(new THREE.Vector3());
        if (c.lengthSq() < 1e-9) return;
        explodeTargets.push({ mesh: o, base: o.position.clone(), dir: c.normalize() });
      }
    });
  }

  function applyExplode(amt) {
    explodeTargets.forEach(function (t) {
      t.mesh.position.copy(t.base).addScaledVector(t.dir, amt * explodeSpread);
    });
    invalidateShadows();
  }

  function applyGhost(on, opacity) {
    if (!currentModel) return;
    if (on) {
      if (!ghostStore) {
        ghostStore = {};
        currentModel.traverse(function (o) {
          if (o.isMesh) {
            var ms = Array.isArray(o.material) ? o.material : [o.material];
            ms.forEach(function (m) { if (m) ghostStore[m.uuid] = { transparent: m.transparent, opacity: m.opacity, depthWrite: m.depthWrite }; });
          }
        });
      }
      currentModel.traverse(function (o) {
        if (o.isMesh) {
          var ms = Array.isArray(o.material) ? o.material : [o.material];
          ms.forEach(function (m) { if (m) { m.transparent = true; m.opacity = opacity; m.depthWrite = false; if (m.userData) m.userData._ghosted = true; m.needsUpdate = true; } });
        }
      });
    } else if (ghostStore) {
      currentModel.traverse(function (o) {
        if (o.isMesh) {
          var ms = Array.isArray(o.material) ? o.material : [o.material];
          ms.forEach(function (m) {
            if (m && ghostStore[m.uuid]) {
              var s = ghostStore[m.uuid];
              m.transparent = s.transparent; m.opacity = s.opacity; m.depthWrite = s.depthWrite;
              if (m.userData) m.userData._ghosted = false;
              m.needsUpdate = true;
            }
          });
        }
      });
      ghostStore = null;
    }
    invalidateShadows();
  }

  // ---- 清理 ----
  function clearModel() {
    if (mixer) { mixer.stopAllAction(); mixer = null; }
    actions = []; currentAction = null; isPlaying = false;
    if (skeletonHelper) { scene.remove(skeletonHelper); skeletonHelper = null; }
    if (bboxHelper) { scene.remove(bboxHelper); bboxHelper.geometry.dispose(); bboxHelper = null; }
    if (selectionHelper) { scene.remove(selectionHelper); selectionHelper.geometry.dispose(); selectionHelper = null; }
    removeClipHelper();
    clearMeasurements();
    selectedObject = null; selectedRow = null; isolateActive = false;
    clipPlanes = []; clipMode = 'off';
    explodeTargets = []; ghostStore = null;
    if (currentModel) {
      scene.remove(currentModel);
      currentModel.traverse(function (o) {
        if (o.geometry) o.geometry.dispose();
        if (o.material) {
          var m = Array.isArray(o.material) ? o.material : [o.material];
          m.forEach(function (mm) {
            if (!mm) return;
            for (var k in mm) { if (mm[k] && mm[k].isTexture) mm[k].dispose(); }
            mm.dispose();
          });
        }
      });
      currentModel = null;
    }
    $('treeBody').innerHTML = '<div class="tree-empty">加载模型后显示构件树</div>';
    $('animPanel').style.display = 'none';
    $('propPanel').innerHTML = '<div class="prop-empty">在模型上点击构件查看属性</div>';
    if ($('fullPropsBtn')) $('fullPropsBtn').disabled = true;
    closeFullProps();
  }

  // ---- UI 绑定 ----
  function bindUI() {
    // v3.26.0：性能/画质一键切换
    if ($('perfToggle')) $('perfToggle').addEventListener('click', function () { setPerfMode(!perfMode); });
    // v3.28.0：胶囊坞两端箭头折叠/展开左右信息段
    [['dockStatLeft', '.dock-arrow.left'], ['dockStatRight', '.dock-arrow.right']].forEach(function (pair) {
      var btn = document.querySelector(pair[1]);
      if (!btn) return;
      btn.addEventListener('click', function () {
        var stat = $(pair[0]);
        if (!stat) return;
        var hidden = stat.classList.toggle('collapsed');
        btn.classList.toggle('collapsed', hidden);
      });
    });
  // BIM 属性字段名中英切换（事件委托：属性面板会重绘）
  if (window.__bimPropsZh === undefined) window.__bimPropsZh = true;
    $('propPanel').addEventListener('click', function (e) {
      if (!e.target) return;
      if (e.target.id === 'bimToggle') {
        window.__bimPropsZh = !window.__bimPropsZh;
        if (selectedObject) showProperties(selectedObject);
        if ($('pmMask') && $('pmMask').classList.contains('open') && selectedObject) {
          fullPropsData = collectFullProps(selectedObject);
          renderFullProps();
        }
        return;
      }
      // 构件颜色覆盖：应用 / 清除
      var row = e.target.closest ? e.target.closest('.color-override-row') : null;
      if (row && (e.target.classList.contains('color-override-set') ||
                  e.target.classList.contains('color-override-clear'))) {
        var eid = row.getAttribute('data-eid');
        if (!eid) return;
        if (e.target.classList.contains('color-override-clear')) delete colorOverrides[eid];
        else {
          var inp = row.querySelector('.color-override-input');
          colorOverrides[eid] = inp ? inp.value : '#8a8f98';
        }
        // 重新采集+应用：克隆材质后再着色，避免共享材质串色
        collectColorOrig(currentModel);
        applyColorMode(colorMode);
        if (selectedObject) showProperties(selectedObject);
        setStatus('构件 ' + eid + ' 颜色已' +
          (e.target.classList.contains('color-override-clear') ? '清除' : '应用'));
      }
    });

    $('openBtn').addEventListener('click', function () { $('fileInput').click(); });
    $('fileInput').addEventListener('change', function (e) { loadFiles(e.target.files); e.target.value = ''; });
    if ($('openDirBtn')) $('openDirBtn').addEventListener('click', function () { $('dirInput').click(); });
    if ($('dirInput')) $('dirInput').addEventListener('change', function (e) { loadFiles(e.target.files); e.target.value = ''; });

    $('bgMode').addEventListener('change', function (e) { setBackground(e.target.value); });
    if ($('colorMode')) {
      $('colorMode').addEventListener('change', function (e) {
        applyColorMode(e.target.value);
        var hasSrc = colorOrig.some(function (r) { return !!r.src; });
        $('colorModeHint').textContent = (e.target.value === 'source' && !hasSrc)
          ? '（该模型无原始色，已回退）' : '';
        setStatus('颜色模式：' + e.target.options[e.target.selectedIndex].text);
      });
    }
    $('gridToggle').addEventListener('change', function (e) {
      gridHelper.visible = e.target.checked;
      if (groundGlow) groundGlow.visible = e.target.checked;
    });
    $('axesToggle').addEventListener('change', function (e) { axesHelper.visible = e.target.checked; });
    $('wireToggle').addEventListener('change', function (e) {
      if (!currentModel) return;
      currentModel.traverse(function (o) { if (o.isMesh) { var m = Array.isArray(o.material) ? o.material : [o.material]; m.forEach(function (mm) { if (mm) mm.wireframe = e.target.checked; }); } });
      invalidateShadows();
    });
    $('autoRotate').addEventListener('change', function (e) { controls.autoRotate = e.target.checked; });
    $('autoRotateSpeed').addEventListener('input', function (e) { controls.autoRotateSpeed = parseFloat(e.target.value); $('autoRotateSpeedVal').textContent = parseFloat(e.target.value).toFixed(1); });
    $('bboxToggle').addEventListener('change', function () { updateBBox(); });
    $('skeletonToggle').addEventListener('change', function (e) { if (skeletonHelper) skeletonHelper.visible = e.target.checked; });

    $('ambientIntensity').addEventListener('input', function (e) {
      var v = parseFloat(e.target.value);
      ambient.intensity = v;
      if (hemi) hemi.intensity = v;   // 半球光属于环境补光，跟随环境光滑块
      $('ambientIntensityVal').textContent = v.toFixed(2);
    });
    $('dirIntensity').addEventListener('input', function (e) { dirLight.intensity = parseFloat(e.target.value); $('dirIntensityVal').textContent = parseFloat(e.target.value).toFixed(2); });
    $('exposure').addEventListener('input', function (e) { renderer.toneMappingExposure = parseFloat(e.target.value); $('exposureVal').textContent = parseFloat(e.target.value).toFixed(2); });
    if ($('emissiveFix')) $('emissiveFix').addEventListener('change', function (e) { applyEmissiveFix(e.target.checked); });

    $('modelScale').addEventListener('input', function (e) {
      var s = parseFloat(e.target.value);
      if (currentModel) currentModel.scale.setScalar(s);
      $('modelScaleVal').textContent = s.toFixed(2);
      if (bboxHelper) updateBBox();
    });

    $('animSelect').addEventListener('change', function (e) { playClip(parseInt(e.target.value, 10)); });
    $('playToggle').addEventListener('click', function () { if (!mixer) return; isPlaying = !isPlaying; $('playToggle').textContent = isPlaying ? '⏸ 暂停' : '▶ 播放'; });
    $('animSpeed').addEventListener('input', function (e) { var v = parseFloat(e.target.value); if (currentAction) currentAction.timeScale = v; $('animSpeedVal').textContent = v.toFixed(2); });

    // 构件完整属性弹窗
    if ($('fullPropsBtn')) $('fullPropsBtn').addEventListener('click', openFullProps);
    if ($('pmClose')) $('pmClose').addEventListener('click', closeFullProps);
    if ($('pmMask')) $('pmMask').addEventListener('click', function (e) { if (e.target === $('pmMask')) closeFullProps(); });
    if ($('pmTabs')) $('pmTabs').addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('.pm-tab') : null;
      if (!b) return;
      pmTab = b.dataset.tab;
      Array.prototype.forEach.call($('pmTabs').querySelectorAll('.pm-tab'), function (x) { x.classList.toggle('active', x === b); });
      renderFullProps();
    });
    if ($('pmCopy')) $('pmCopy').addEventListener('click', function () {
      var txt = pmJSONText();
      var ta = document.createElement('textarea'); ta.value = txt; ta.style.position = 'fixed'; ta.style.left = '-9999px';
      document.body.appendChild(ta); ta.select();
      var ok = false; try { ok = document.execCommand('copy'); } catch (e) {}
      document.body.removeChild(ta);
      setStatus(ok ? '完整属性 JSON 已复制到剪贴板' : '复制失败，请在「原始 JSON」标签手动复制');
    });
    if ($('pmSave')) $('pmSave').addEventListener('click', function () {
      var txt = pmJSONText();
      var name = (selectedObject && selectedObject.name ? selectedObject.name.replace(/[\\/:*?"<>|]/g, '_') : 'component') + '_完整属性.json';
      var blob = new Blob([txt], { type: 'application/json;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a'); a.href = url; a.download = name; document.body.appendChild(a); a.click();
      document.body.removeChild(a); setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      setStatus('已另存：' + name);
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && $('pmMask') && $('pmMask').classList.contains('open')) closeFullProps(); });

    // 构件树
    $('treeSearch').addEventListener('input', function (e) { treeSearch(e.target.value); });
    $('treeAll').addEventListener('click', function () { treeSetAll(true); });
    $('treeNone').addEventListener('click', function () { treeSetAll(false); });
    $('treeExpand').addEventListener('click', function () { treeExpandAll(true); });
    $('treeCollapse').addEventListener('click', function () { treeExpandAll(false); });

    // 构件树维度视图切换（构件 / 项目浏览器 / 专业 / 楼层）
    if ($('dimMode')) {
      $('dimMode').addEventListener('click', function (e) {
        var btn = e.target.closest ? e.target.closest('.seg-btn') : null;
        if (!btn) return;
        var mode = btn.dataset.mode;
        if (!mode || mode === currentTreeMode) return;
        switchTreeMode(mode);
      });
    }
    if ($('floorHeight')) $('floorHeight').addEventListener('input', function () {
      var fh = parseFloat(this.value) || 3;
      if ($('floorHeightVal')) $('floorHeightVal').textContent = fh.toFixed(1);
      // v3.39.6：只在「楼层」页签重建树（该滑块仅影响无标高/楼层名构件的层高估算）；
      // 去掉原先非楼层页签里无可见效果的 computeDims() 全量遍历。
      if (currentTreeMode === 'floor' && currentModel) buildComponentTree(currentModel, currentTreeMode);
    });
    // 构件树行内「导出该层级 / 该目录」按钮（事件委托）
    $('treeBody').addEventListener('click', function (e) {
      var btn = e.target.closest ? e.target.closest('.exp-btn') : null;
      if (!btn) return;
      e.stopPropagation();
      if (btn.dataset.group && groupRows[btn.dataset.group]) {
        var g = groupRows[btn.dataset.group];
        exportGroupGLB(g.meshes, g.name);
        return;
      }
      var node = treeNodes[btn.dataset.id];
      if (node) exportSubtreeGLB(node, nodeLabel(node, 0));
    });

    // 剖切
    $('clipMode').addEventListener('change', updateClip);
    $('clipAxis').addEventListener('change', updateClip);
    $('clipPos').addEventListener('input', function (e) { $('clipPosVal').textContent = parseFloat(e.target.value).toFixed(0) + '%'; updateClip(); });
    $('clipFlip').addEventListener('change', updateClip);
    ['boxXmin', 'boxXmax', 'boxYmin', 'boxYmax', 'boxZmin', 'boxZmax'].forEach(function (id) {
      $('' + id).addEventListener('input', function (e) {
        var v = parseFloat(e.target.value);
        $(id + 'Val').textContent = (bounds ? axisCoord(v, id.charAt(3).toLowerCase()).toFixed(2) : v.toFixed(2));
        updateClip();
      });
    });

    // 选择 / 测量 / 属性
    $('modeSelect').addEventListener('click', function () { setMode('select'); });
    $('modeMeasure').addEventListener('click', function () { setMode('measure'); });
    $('isolateBtn').addEventListener('click', isolateSelected);
    $('showAllBtn').addEventListener('click', showAll);
    $('focusBtn').addEventListener('click', function () { if (selectedObject) { var b = new THREE.Box3().setFromObject(selectedObject); frameObject(b); } else setStatus('请先选中一个构件'); });
    $('clearMeasure').addEventListener('click', function () { clearMeasurements(); setStatus('已清除测量标注'); });

    // 分解 / 透视
    $('explode').addEventListener('input', function (e) { var v = parseFloat(e.target.value); applyExplode(v); $('explodeVal').textContent = Math.round(v * 100) + '%'; });
    $('ghostToggle').addEventListener('change', function (e) { applyGhost(e.target.checked, parseFloat($('ghostOpacity').value)); });
    $('ghostOpacity').addEventListener('input', function (e) { var v = parseFloat(e.target.value); if ($('ghostToggle').checked) applyGhost(true, v); $('ghostOpacityVal').textContent = v.toFixed(2); });

    $('resetView').addEventListener('click', function () { if (currentModel) frameModel(); else { camera.position.set(3, 2, 4); controls.target.set(0, 0, 0); controls.update(); } });
    $('screenshot').addEventListener('click', screenshot);
    $('exportBtn').addEventListener('click', exportGLB);

    // 捕获导出器内部未处理的异步异常（如贴图 toBlob 的 Promise 被静默 reject），给出明确提示而非卡死
    if (!window.__exportErrBound) {
      window.__exportErrBound = true;
      window.addEventListener('unhandledrejection', function (e) {
        if (exporting) { setStatus('导出异常：' + (e.reason && e.reason.message ? e.reason.message : e.reason)); exporting = false; }
      });
      window.addEventListener('error', function (e) {
        if (exporting) { setStatus('导出异常：' + (e.message || (e.error && e.error.message) || '未知错误')); exporting = false; }
      });
    }
  }

  function bindInteraction() {
    var canvas = $('canvas3d');
    var down = null, dragging = false;
    canvas.addEventListener('pointerdown', function (e) { down = { x: e.clientX, y: e.clientY }; dragging = false; });
    canvas.addEventListener('pointermove', function (e) { if (down && (Math.abs(e.clientX - down.x) > 4 || Math.abs(e.clientY - down.y) > 4)) dragging = true; });
    canvas.addEventListener('pointerup', function (e) {
      if (down && !dragging) handleClick(e);
      down = null;
    });
  }

  function handleClick(e) {
    if (!currentModel) return;
    var cands = getPickCandidates(e);
    if (!cands.length) {
      _lastPick = null;
      if (!measureMode) {
        selectedObject = null;
        if (selectionHelper) { scene.remove(selectionHelper); selectionHelper.geometry.dispose(); selectionHelper = null; }
        if (selectedRow) { selectedRow.classList.remove('selected'); selectedRow = null; }
        showProperties(null);
      }
      return;
    }
    if (measureMode) { _lastPick = null; addMeasurePoint(cands[0].point); return; }
    // 同位置连续点击（1.8s 内、位移 ≤4px）在候选列表中循环：穿透透明层 / 切换重叠构件
    var now = (window.performance && performance.now) ? performance.now() : Date.now();
    var idx = 0;
    if (_lastPick && Math.abs(e.clientX - _lastPick.x) <= 4 && Math.abs(e.clientY - _lastPick.y) <= 4 &&
        (now - _lastPick.t) <= 1800) {
      idx = (_lastPick.idx + 1) % cands.length;
    }
    _lastPick = { x: e.clientX, y: e.clientY, t: now, idx: idx };
    var obj = pickComponentOf(cands[idx].object);   // v3.39.2：通用 GLB 命中的零件归并到组件组（整台显示器）
    selectObject(obj);
    revealInFamilyTree(obj);   // v3.39.0：项目浏览器跳到对应构件
    var msg = '已选中：' + (obj.name || obj.type);
    if (cands.length > 1) msg += '（' + (idx + 1) + '/' + cands.length + '，同位置再次点击切换重叠构件）';
    setStatus(msg);
  }

  // 递归读取拖拽的文件夹条目（webkitGetAsEntry），收集其中的文件
  function readEntryFiles(entry, out, done) {
    try {
      if (entry.isFile) {
        entry.file(function (f) { out.push(f); done(); }, function () { done(); });
      } else if (entry.isDirectory) {
        var reader = entry.createReader();
        function readMore() {
          reader.readEntries(function (batch) {
            if (!batch || !batch.length) { done(); return; }   // 读到空批次才算这个目录结束
            var pending = batch.length;
            for (var i = 0; i < batch.length; i++) {
              readEntryFiles(batch[i], out, function () { if (--pending === 0) readMore(); });
            }
          }, function () { done(); });
        }
        readMore();
      } else { done(); }
    } catch (e) { done(); }
  }

  function bindDragDrop() {
    var overlay = $('dropOverlay'); var depth = 0;
    window.addEventListener('dragenter', function (e) { e.preventDefault(); depth++; overlay.style.display = 'flex'; });
    window.addEventListener('dragover', function (e) { e.preventDefault(); });
    window.addEventListener('dragleave', function (e) { e.preventDefault(); depth--; if (depth <= 0) { depth = 0; overlay.style.display = 'none'; } });
    window.addEventListener('drop', function (e) {
      e.preventDefault(); depth = 0; overlay.style.display = 'none';
      var dt = e.dataTransfer; if (!dt) return;
      var items = dt.items;
      // 优先用 webkitGetAsEntry 以支持拖入文件夹
      if (items && items.length && items[0].webkitGetAsEntry) {
        var entries = [];
        for (var i = 0; i < items.length; i++) {
          var en = items[i] && items[i].webkitGetAsEntry ? items[i].webkitGetAsEntry() : null;
          if (en) entries.push(en);
        }
        if (!entries.length) { if (dt.files && dt.files.length) loadFiles(dt.files); return; }
        var files = [], pending = entries.length, fired = false;
        function finish() { if (--pending === 0 && !fired) { fired = true; loadFiles(files); } }
        for (var k = 0; k < entries.length; k++) readEntryFiles(entries[k], files, finish);
      } else if (dt.files && dt.files.length) {
        loadFiles(dt.files);
      }
    });
  }

  function screenshot() {
    syncDepthRange();
    renderer.render(scene, camera);
    var src = renderer.domElement;
    var tmp = document.createElement('canvas');
    tmp.width = src.width; tmp.height = src.height;
    var ctx = tmp.getContext('2d');
    ctx.drawImage(src, 0, 0);
    // v3.28.3：发布版移除水印，直接导出画面
    var url = tmp.toDataURL('image/png');
    var a = document.createElement('a'); a.href = url; a.download = 'glb-preview-' + Date.now() + '.png';
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setStatus('已导出截图 PNG（含水印）');
  }

  // ======== 导出与压缩 ========
  // 压缩原理：贴图降采样（GLTFExporter.maxTextureSize 限制边长）+ 转 JPEG（改 texture.format 让导出器选 JPEG）。
  // 几何保持原精度（后续可接 Draco）。导出前临时改写贴图格式，导出完成后立即还原，不影响当前预览。
  // 通用内核：对任意 rootObj 执行格式改写 + 导出 + 下载 + 回调。
  // 注意：GLTFExporter r128 的 onDone 仅在 Promise.all(pending) 完成后触发且无 .catch；
  //       一旦 processInput 同步抛错或某张贴图 toBlob 的 Promise 被静默 reject，onDone 永不到达。
  //       因此这里用 try/catch + 全局 unhandledrejection/error 监听 + 超时兜底，确保任何失败都给出明确提示而非卡死。
  var exporting = false;   // 导出进行中标志，用于捕获导出器内部未处理的异步异常

  // 把 BufferAttribute（含 index / morph 目标）统一为 GLTFExporter r128 支持的数组类型。
  // 真实模型常见两类"野路子"属性：① Int16Array/Uint8ClampedArray 等不受支持的类型；
  // ② 量化交错属性（interleaved + normalized，如 quantized glTF）。r128 的 processAccessor 仅接受
  // Float32Array / Uint32Array / Uint16Array / Uint8Array，且对交错/非整数倍长度会触发
  // "Unsupported bufferAttribute component type" / "Offset is outside the bounds of the DataView"。
  // 这里总是重建为「连续的 Float32Array，长度恰好 = count*itemSize」：用 getX/getY/getZ/getW 取值
  // （对交错属性自动按 stride 取值，不依赖 BufferGeometry.clone 的反交错），normalized 按有符号/无符号
  // 正确反归一化。彻底规避上述两类错误。
  function fixBufferAttribute(attr, isIndex) {
    if (!attr) return attr;
    var arr = attr.array;
    if (!arr) return attr;
    var ctor = arr.constructor;
    var supported = (ctor === Float32Array || ctor === Uint32Array || ctor === Uint16Array || ctor === Uint8Array);
    var itemSize = attr.itemSize || 1;
    var count = (attr.count != null) ? attr.count : Math.floor(arr.length / itemSize);

    if (isIndex) {
      if (supported && arr.length === count) return attr;
      var max = 0;
      for (var ii = 0; ii < count; ii++) { var iv = attr.getX(ii); if (iv > max) max = iv; }
      var idx = (max > 65535) ? new Uint32Array(count) : new Uint16Array(count);
      for (var ii2 = 0; ii2 < count; ii2++) idx[ii2] = attr.getX(ii2);
      return new THREE.BufferAttribute(idx, 1);
    }

    // 已支持类型、连续数组（长度恰好 count*itemSize）、且非交错 → 原样保留，避免无谓拷贝
    if (supported && !attr.isInterleavedBufferAttribute && (arr.length === count * itemSize)) return attr;

    // 重建为连续 Float32Array
    var out = new Float32Array(count * itemSize);
    var div = (ctor === Int16Array) ? 32767 : (ctor === Int8Array ? 127 : (ctor === Uint16Array ? 65535 : 255));
    for (var i = 0; i < count; i++) {
      for (var a = 0; a < itemSize; a++) {
        var v;
        if (itemSize > 4) v = arr[i * itemSize + a];                 // MAT4 等：非交错直接按下标取
        else if (a === 0) v = attr.getX(i);
        else if (a === 1) v = attr.getY(i);
        else if (a === 2) v = attr.getZ(i);
        else v = attr.getW(i);
        if (attr.normalized) v = v / div;                            // 反归一化到 0..1
        out[i * itemSize + a] = v;
      }
    }
    return new THREE.BufferAttribute(out, itemSize, false);
  }

  function normalizeGeometry(src) {
    if (!src) return src;
    var g = src.clone(); // clone 仅浅复制属性数组引用，下面整体替换为规范化后的新属性
    var names = Object.keys(g.attributes);
    for (var n = 0; n < names.length; n++) {
      var name = names[n];
      g.setAttribute(name, fixBufferAttribute(g.attributes[name], false));
    }
    if (g.index) g.setIndex(fixBufferAttribute(g.index, true));
    if (g.morphAttributes) {
      Object.keys(g.morphAttributes).forEach(function (sem) {
        g.morphAttributes[sem] = g.morphAttributes[sem].map(function (ma) { return fixBufferAttribute(ma, false); });
      });
    }
    // 复位 drawRange，避免 truncateDrawRange 结合非完整 count 产生不一致的分量数
    g.setDrawRange(0, Infinity);
    return g;
  }

  // 为导出准备一份独立副本：隔离几何体与材质，避免改动正在显示的原始场景，
  // 同时修正导出器不支持的 BufferAttribute 类型。
  function buildExportClone(rootObj) {
    var c = rootObj.clone(true);
    c.traverse(function (o) {
      if (o.isMesh || o.isLine || o.isPoints) {
        o.geometry = normalizeGeometry(o.geometry);
        if (o.material) {
          o.material = Array.isArray(o.material)
            ? o.material.map(function (mm) { return mm ? mm.clone() : mm; })
            : o.material.clone();
        }
      }
    });
    return c;
  }

  // 把作者信息写入导出 GLB 的 asset 元数据（generator 字段 + extras）。
  // GLB 为二进制容器：12 字节头 + JSON chunk + BIN chunk；各 chunk 需 4 字节对齐。
  // 解析后改写 asset，再按规范重建容器；任何异常都返回 null，由调用方回退到原始 glb。
  function injectGLBAuthorMeta(arrayBuffer) {
    try {
      if (!arrayBuffer || arrayBuffer.byteLength < 20) return null;
      var dv = new DataView(arrayBuffer);
      if (dv.getUint32(0, true) !== 0x46546C67) return null; // 'glTF' magic
      var version = dv.getUint32(4, true);

      // 通用解析：按 (chunkLength + chunkType + chunkData) 遍历全部 chunk，
      // 只重建 JSON chunk，其它 chunk（BIN 及任何扩展 chunk）原样保留。
      var chunks = [], off = 12;
      while (off + 8 <= arrayBuffer.byteLength) {
        var len = dv.getUint32(off, true);
        var type = dv.getUint32(off + 4, true);
        if (off + 8 + len > arrayBuffer.byteLength) return null; // 源已损坏，放弃注入
        chunks.push({ type: type, data: new Uint8Array(arrayBuffer, off + 8, len) });
        off += 8 + len;
      }
      var jsonChunk = null;
      for (var i = 0; i < chunks.length; i++) {
        if (chunks[i].type === 0x4E4F534A) { jsonChunk = chunks[i]; break; } // 'JSON'
      }
      if (!jsonChunk) return null;

      var json = JSON.parse(new TextDecoder().decode(jsonChunk.data));
      if (!json.asset) json.asset = {};
      json.asset.generator = (json.asset.generator || 'THREE.GLTFExporter') +
        ' | BIM_GO by 刘志海 lzh11233@163.com';
      json.asset.extras = { author: '刘志海', authorEmail: 'lzh11233@163.com' };

      // 必须按 UTF-8【字节长度】补齐到 4 的倍数（中文 3 字节/字），且 chunk 长度字段与写入字节必须一致。
      var jsonBytes = new TextEncoder().encode(JSON.stringify(json));
      var jp = (4 - (jsonBytes.length % 4)) % 4;
      var jsonOut = new Uint8Array(jsonBytes.length + jp); // 尾部补 0x20（空格），符合 glTF 规范
      jsonOut.set(jsonBytes, 0);
      for (var p = jsonBytes.length; p < jsonOut.length; p++) jsonOut[p] = 0x20;

      // 替换 JSON chunk，其余 chunk 原样拷贝（避免把 BIN 头当数据写回的经典错误）
      var rebuilt = [], replaced = false;
      for (var k = 0; k < chunks.length; k++) {
        if (!replaced && chunks[k].type === 0x4E4F534A) { rebuilt.push({ type: 0x4E4F534A, data: jsonOut }); replaced = true; }
        else rebuilt.push(chunks[k]);
      }
      if (!replaced) rebuilt.unshift({ type: 0x4E4F534A, data: jsonOut });

      var total = 12;
      for (var m = 0; m < rebuilt.length; m++) total += 8 + rebuilt[m].data.length;
      var out = new ArrayBuffer(total);
      var ow = new DataView(out), ou = new Uint8Array(out);
      ow.setUint32(0, 0x46546C67, true); // magic
      ow.setUint32(4, version, true);
      ow.setUint32(8, total, true);
      var pos = 12;
      for (var n = 0; n < rebuilt.length; n++) {
        ow.setUint32(pos, rebuilt[n].data.length, true);
        ow.setUint32(pos + 4, rebuilt[n].type, true);
        ou.set(rebuilt[n].data, pos + 8);
        pos += 8 + rebuilt[n].data.length;
      }
      return out;
    } catch (e) {
      console.warn('GLB工具：注入作者元数据失败，回退原始 GLB', e);
      return null;
    }
  }

  function exportRootWithOptions(rootObj, defaultName, opts, onAfter) {
    var toJpeg = ($('expFormat').value === 'jpeg');
    var target = toJpeg ? THREE.RGBFormat : THREE.RGBAFormat;
    var restore = [];
    rootObj.traverse(function (o) {
      if (!o.isMesh) return;
      var ms = Array.isArray(o.material) ? o.material : [o.material];
      ms.forEach(function (m) {
        if (!m) return;
        ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'aoMap', 'emissiveMap', 'alphaMap', 'bumpMap', 'displacementMap', 'specularMap'].forEach(function (k) {
          var t = m[k];
          if (t && t.isTexture) { restore.push({ tex: t, fmt: t.format }); t.format = target; }
        });
      });
    });
    var exporter = new THREE.GLTFExporter();
    var done = false;
    exporting = true;
    function finish(success, glb, err) {
      if (done) return;
      done = true; exporting = false;
      restore.forEach(function (r) { r.tex.format = r.fmt; });   // 还原贴图格式
      if (!success) {
        setStatus('导出失败：' + (err && err.message ? err.message : err));
        if ($('exportBtn')) $('exportBtn').disabled = false;
        return;
      }
      var name = (defaultName || 'model_compressed').trim();
      if (name.toLowerCase().indexOf('.glb') === -1) name += '.glb';
      var metaGlb = injectGLBAuthorMeta(glb);   // 注入作者/技术支持元数据，失败回退原 glb
      var blob = new Blob([metaGlb || glb], { type: 'model/gltf-binary' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a'); a.href = url; a.download = name;
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(url); }, 4000);
      if (onAfter) onAfter(glb, name);
    }
    try {
      exporter.parse(rootObj, function (glb) { finish(true, glb); }, opts);
    } catch (err) {
      finish(false, null, err);
      return;
    }
    // 兜底：45s 内未完成（导出器内部 Promise 被静默 reject，如超大贴图 toBlob 失败、不支持的类型）时给出提示
    setTimeout(function () {
      if (!done) finish(false, null, new Error('导出超时：导出器未回调（常见原因：贴图边长过大，或含 InstancedMesh / 蒙皮等导出器不支持的类型）'));
    }, 45000);
  }

  function exportGLB() {
    if (!currentModel) { setStatus('请先加载模型再导出'); return; }
    var keepAnims = $('expKeepAnims').checked;
    var onlyVisible = $('expVisible').checked;
    var name = ($('expName').value || 'model_compressed').trim();
    $('exportBtn').disabled = true;
    setStatus('正在导出压缩模型…');
    var rootForExport = buildExportClone(currentModel); // 隔离场景 + 规范化属性类型
    var opts = {
      binary: true,
      maxTextureSize: parseInt($('expMaxEdge').value, 10) || 16384,
      onlyVisible: onlyVisible,
      animations: keepAnims ? currentClips : []
    };
    exportRootWithOptions(rootForExport, name, opts, function (glb, outName) {
      var outBytes = glb.byteLength;
      var ratioTxt = '';
      if (lastLoadedBytes > 0) {
        var ratio = outBytes / lastLoadedBytes;
        var saved = (1 - ratio) * 100;
        ratioTxt = '（原始 ' + formatBytes(lastLoadedBytes) + ' → 压缩 ' + (ratio * 100).toFixed(0) + '%，节省 ' + saved.toFixed(0) + '%）';
      }
      $('expResult').innerHTML = '✅ 已导出 ' + outName + '：' + formatBytes(outBytes) + ratioTxt;
      setStatus('导出完成：' + formatBytes(outBytes) + ratioTxt);
      $('exportBtn').disabled = false;
    });
  }

  // 导出构件树中某个节点（含其全部子构件）为独立 GLB，并保留其在模型中的世界位置
  function exportSubtreeGLB(node, rawName) {
    if (!node) return;
    node.updateWorldMatrix(true, true);
    var clone = node.clone(true);
    // 克隆体置于单位场景，故直接以节点的世界矩阵作为克隆体的局部变换（烘焙世界位置，避免重复叠加父级变换）
    node.matrixWorld.decompose(clone.position, clone.quaternion, clone.scale);
    clone = buildExportClone(clone); // 隔离几何体/材质 + 规范化属性类型
    var tempScene = new THREE.Scene();
    tempScene.add(clone);
    var name = (rawName || 'subtree').replace(/[\\/:*?"<>|]/g, '_');
    var opts = {
      binary: true,
      maxTextureSize: parseInt($('expMaxEdge').value, 10) || 16384,
      onlyVisible: false,
      animations: []
    };
    setStatus('正在导出层级 GLB：' + name);
    exportRootWithOptions(tempScene, name, opts, function (glb, outName) {
      setStatus('已导出层级 GLB：' + outName + '（' + formatBytes(glb.byteLength) + '）');
    });
  }

  // 导出维度视图父级目录（合成目录）：把该目录下全部构件克隆并烘焙世界位置后整体导出
  function exportGroupGLB(meshes, title) {
    if (!meshes || !meshes.length) { setStatus('该目录没有可导出的构件'); return; }
    var tempScene = new THREE.Scene();
    meshes.forEach(function (m) {
      m.updateWorldMatrix(true, false);
      var c = m.clone(true);
      // 克隆体直接挂到临时场景，故用原节点世界矩阵作为其局部变换（烘焙世界位置，避免父级变换重复叠加）
      m.matrixWorld.decompose(c.position, c.quaternion, c.scale);
      tempScene.add(c);
    });
    tempScene = buildExportClone(tempScene); // 规范化属性类型 + 隔离几何体/材质
    var name = (title || '目录').replace(/[\\/:*?"<>|]/g, '_');
    var opts = {
      binary: true,
      maxTextureSize: parseInt($('expMaxEdge').value, 10) || 16384,
      onlyVisible: false,
      animations: []
    };
    setStatus('正在导出目录 GLB：' + name + '（' + meshes.length + ' 个构件）…');
    exportRootWithOptions(tempScene, name, opts, function (glb, outName) {
      setStatus('已导出目录 GLB：' + outName + '（' + meshes.length + ' 个构件，' + formatBytes(glb.byteLength) + '）');
    });
  }

  function onResize() {
    var vp = $('viewport'); var w = vp.clientWidth || 1, h = vp.clientHeight || 1;
    renderer.setSize(w, h, true); camera.aspect = w / h; camera.updateProjectionMatrix();
  }

  // v3.38.0：动态收紧近/远裁剪面——相机在模型包围球外时 near 推到「到球面距离的一半」，
  // far 只包住包围球；球内则按观察距离收紧。深度分辨率提升 1~2 个数量级，
  // 抑制贴面/共面 z-fighting；只改投影矩阵参数，零 GPU 额外开销（不启用对数深度）。
  var _lastNear = 0, _lastFar = 0;
  function syncDepthRange() {
    if (!camera || !currentModel) return;
    var span = modelMaxDim || 1;
    var R = _sceneRadius || span * 0.9;
    var camDistCenter = camera.position.length();     // frameModel 已把模型中心移到原点
    var dist = camera.position.distanceTo(controls.target);
    // v3.38.1：用真实模型 AABB 距离而非「放大 1.25 倍的包围球」判定球外：
    // 相机距模型尚远却被判为球内时会落到 span×0.5% 小 near（启元 0.786m），
    // 共面深度偏移在该处被放大到 16cm；AABB 距离 50m→near 25m，偏移仅毫米级。
    var outside = _sceneBox ? _sceneBox.distanceToPoint(camera.position)
                            : (camDistCenter - R);
    var near = outside > 0.05
      ? Math.max(0.02, outside * 0.5)
      : Math.max(0.02, Math.min(dist * 0.01, span * 0.005));
    // 目标点永远不被裁掉
    near = Math.min(near, Math.max(0.02, dist * 0.5));
    var far = Math.max(camDistCenter + Math.max(R, span * 1.5), dist + span * 2) * 1.05;
    if (Math.abs(near - _lastNear) > near * 0.02 || Math.abs(far - _lastFar) > far * 0.02) {
      camera.near = near; camera.far = far; camera.updateProjectionMatrix();
      _lastNear = near; _lastFar = far;
    }
  }

  function animate() {
    requestAnimationFrame(animate);
    var delta = clock.getDelta();
    if (mixer && isPlaying) mixer.update(delta);
    controls.update();
    updateLabels();
    syncDepthRange();
    renderer.render(scene, camera);
    // 仪表台帧率采样（每 20 帧刷新折线图）
    fpsTick++;
    if (delta > 0) {
      fpsHistory.push(1 / delta);
      if (fpsHistory.length > 60) fpsHistory.shift();
      if (fpsTick % 20 === 0) {
        updateFpsChart();
        // v3.26.0：画质模式连续低帧自动降级到性能模式，保证大模型可流畅操作
        if (!perfMode && currentModel && fpsHistory.length >= 40) {
          var _avg = 0;
          for (var _i = 0; _i < fpsHistory.length; _i++) _avg += fpsHistory[_i];
          _avg /= fpsHistory.length;
          if (_avg < 28) {
            if (++lowFpsStreak >= 3) {
              setPerfMode(true); lowFpsStreak = 0;
              setStatus('已自动切换性能模式提升帧率（点击仪表台「性能」可切回画质）');
            }
          } else lowFpsStreak = 0;
        }
      }
    }
  }

  function setStatus(msg) { $('status').textContent = msg; }

  // ---- 模型加载遮罩（v3.6.2）：切模型时虚化旧画面 + 真实进度 ----
  function loadOverlayShow(title, sub) {
    var ov = $('loadOverlay'); if (!ov) return;
    if (title) $('loTitle').textContent = title;
    if (sub) $('loSub').textContent = sub;
    $('loPct').textContent = '—';
    $('loBar').style.width = '0%';
    ov.classList.add('show');
  }
  function loadOverlayProgress(pct, label) {
    var ov = $('loadOverlay'); if (!ov || !ov.classList.contains('show')) return;
    $('loBar').style.width = Math.max(0, Math.min(100, pct)) + '%';
    $('loPct').textContent = Math.round(pct) + '%';
    if (label) $('loSub').textContent = label;
  }
  function loadOverlayHide() {
    var ov = $('loadOverlay'); if (ov) ov.classList.remove('show');
  }

  // ---- RVT2GLB 集成：从本地转换服务直接加载 ----
  // 转换页完成后以 /preview/?job=xxx&file=yyy.glb 打开本页。
  // 这里按 1 MB 分块拉取服务端临时目录中的 GLB，组装为带 _blob 的虚拟 File，
  // 复用既有 loadFiles() 链路（构件树 / 属性 / 剖切 / 导出等能力全部保留）。
  // 不带参数时（独立双击打开预览器）完全走原逻辑，两种用法互不干扰。
  function queryParams() {
    var out = {}, s = String(location.search || '').replace(/^\?/, '');
    s.split('&').forEach(function (p) {
      if (!p) return;
      var kv = p.split('=');
      try { out[decodeURIComponent(kv[0])] = decodeURIComponent(kv[1] || ''); } catch (e) {}
    });
    return out;
  }

  function loadFromConverterService(job, file) {
    if (!job || !file) {                             // 未传参时读 URL（直接打开 /preview/?job=...）
      var q = queryParams();
      job = q.job; file = q.file;
    }
    if (!job || !file) return false;                 // 没有参数：保持原有本地文件用法
    if (!/\.(glb|gltf)$/i.test(file)) {
      setStatus('转换服务指定的文件不是 GLB/GLTF：' + file);
      return true;
    }
    setStatus('正在从本地转换服务读取：' + file);
    loadOverlayShow('正在加载模型', file);
    var CHUNK = 1 << 20, parts = [], off = 0, totalSize = 0;
    function fail(err) { loadOverlayHide(); setStatus('加载失败：' + (err && err.message ? err.message : err)); }
    function finish() {
      if (!parts.length) { fail(new Error('服务返回了空文件')); return; }
      var blob = new Blob(parts, { type: /\.gltf$/i.test(file) ? 'model/gltf+json' : 'model/gltf-binary' });
      loadOverlayProgress(100, '正在解析模型…');
      $('loTitle').textContent = '正在解析模型';
      setStatus('已读取 ' + formatBytes(blob.size) + '，正在解析模型…');
      loadFiles([{ name: file, size: blob.size, _blob: blob }]);
    }
    function next() {
      var url = '/chunk?job=' + encodeURIComponent(job) + '&file=' + encodeURIComponent(file) +
        '&offset=' + off + '&len=' + CHUNK + '&_=' + Date.now();
      fetch(url, { cache: 'no-store' }).then(function (r) {
        if (r.status === 404) throw new Error('本地服务里找不到该文件，请确认转换页面仍开着');
        if (!r.ok) throw new Error('HTTP ' + r.status);
        var total = Number(r.headers.get('X-Total-Size')) || 0;
        if (total) totalSize = total;
        return r.arrayBuffer().then(function (ab) { return { ab: ab, total: total }; });
      }).then(function (res) {
        var n = res.ab.byteLength;
        if (n) { parts.push(res.ab); off += n; }
        if (totalSize) loadOverlayProgress(off / totalSize * 92, '读取中 ' + formatBytes(off) + ' / ' + formatBytes(totalSize));
        if ((res.total && off >= res.total) || !n) { finish(); return; }
        next();
      }).catch(fail);
    }
    next();
    return true;
  }

  function formatBytes(b) {
    if (b == null) return '-';
    if (b < 1024) return b + ' B';
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KB';
    return (b / 1024 / 1024).toFixed(2) + ' MB';
  }

  if (typeof THREE === 'undefined') {
    window.addEventListener('DOMContentLoaded', function () { setStatus('错误：未能加载 Three.js 库，请确认 lib/ 目录完整。'); });
  } else {
    window.addEventListener('DOMContentLoaded', function () {
      init();
      loadFieldGroupsConfig();   // 自定义字段分组（field_groups.json）
      // 颜色覆盖：配置文件 + URL 参数（?colors=id:hex,id:hex），还原 Revit 视图着色
      loadColorOverridesConfig(function () {
        if (currentModel) { collectColorOrig(currentModel); applyColorMode(colorMode); }
      });
      loadFromConverterService();   // 带 job/file 参数时自动加载刚转换出的模型
    });
  }

  // ======== 取值逻辑语法（四页签目录树）：与代码同源，供开发人员查阅 ========
  // 每个页签的取值分"数据源优先级"与"匹配规则"两层；修改目录树逻辑时必须同步本表。
  // 暴露 window.BIMGO_TREE_LOGIC 供外部脚本/文档生成器调用。
  var TREE_LOGIC = {
    version: "3.11.0",
    updated: "2026-12-22",
    // 通用：真实属性读取入口。所有页签共用同一套权威数据，缺失才回退启发式。
    common: {
      source: "node.userData.revit_properties_zh → revit_properties → (空则启发式)",
      fields_from_glb: "转码层 inject_props.py 写入 GLB extras；前端 realProps(o) 读取",
      source_mark: "node.userData.dimSource[dim] = 'revit'(真实属性) | 'inferred'(启发式)",
      root: "五页签顶层统一合成行「全部 (N)」：默认展开，不对应单个 3D 节点；勾选联动全部构件显隐，⤓ 导出全部；各级目录勾选态由 groupRows[].meshes 数据驱动回算（refreshTreeChecks）。",
      note: "颜色/属性/构件树三处共用 realProps()，口径一致；属性缺失时回退名称推断。"
    },
    tabs: {
      family: {
        name: "项目浏览器",
        structure: "全部 → 族类别 → 族 → 类型（「全部」为顶层显隐入口，其下三级惰性构建）",
        priority: [
          "① 真实类别：realProps(o)['类别'] 或 ['Category']，有值直接用（source=revit）",
          "② 回退：构件名+祖先名拼接后按 REVIT_CAT_RULES 关键词匹配",
          "③ 都不中 → '其他'"
        ],
        family_name: "族名 = realProps['类型名称'] / ['Type Name']，缺失时 extractFamilyName(名称)：去编号前缀 + LOD/mesh/版本/尺寸后缀",
        rules: "REVIT_CAT_RULES 18 类：幕墙/栏杆扶手/楼梯/门/窗/天花板/屋顶/楼板/墙/柱/梁/基础/风管/电缆桥架/管道/照明设备/家具/绿化景观/机械设备"
      },
      default: {
        name: "默认分类",
        structure: "全部 → 默认分类（或 Revit 模型沿用 类别 → 族 → 类型）→ 整件组件 → 零件（通用 GLB）",
        priority: [
          "① Revit 模型（存在任意 element_id / revit_properties）：与项目浏览器同构，按真实类别树展示",
          "② 无 Revit 属性的通用 GLB：按组件名称关键词归入 隔断屏风 / 电脑与显示设备 / 办公设备 / 照明灯具 / 绿植景观 / 办公家具 / 生活用品",
          "③ 规则未命中统一归入「默认分类」；加载通用 GLB 时自动选中本页签"
        ],
        rules: "GENERIC_CAT_RULES 关键词规则 + GENERIC_CAT_FALLBACK='默认分类'；分类下按 GLB 原始组件组（Group）整件展示，点击零件归并到组件；支持勾选显隐与导出。项目浏览器仍只负责 Revit 类别→族→类型，二者互不影响。"
      },
      discipline: {
        name: "专业",
        structure: "全部 → 专业 → 系统分类 → 系统类型（末级不展开到构件；v3.11.0 增「全部」）",
        priority: [
          "① 一级专业：系统类型/分类 → sysTypeToDiscipline()（燃气>暖通>给排水>电气）→ 真实类别 → 名称关键词 → 其他",
          "② 二级系统分类：realProps['系统分类'] / mep_system_classification，空→'未分系统'",
          "③ 三级系统类型：realProps['系统类型'] / mep_system_type，'$'/空→'未分类型'（末级，点击框选整组）"
        ],
        rules: "sysTypeToDiscipline：燃气|gas→燃气；采暖|供暖|热水|冷冻水|冷却水|空调|通风|送风|回风|新风|排风|排烟|暖通|hvac→暖通；给排水|给水|排水|消防|喷淋|污水|雨水|废水|中水→给排水；电气|照明|桥架|电缆|配电→电气",
        well_link: "本页签勾选/取消任一分组使系统构件被隐藏（即正在按专业/系统筛选）时，含「可见性」组的管井不再按自身分组，而按『可见性勾选项 ∩ 当前可见系统构件对应的专业（污/废/给/雨/燃/电/消）』有交集才显示；未筛选时管井按原勾选显隐。",
        caution: "v3.7.2 修复：'采暖热水供水'含'水'字，旧规则先命中给排水（错）；现暖通规则在前。"
      },
      system: {
        name: "系统",
        structure: "全部 → 系统分类 → 系统类型（末级不展开到构件；v3.11.0 增「全部」）",
        priority: [
          "① 一级系统分类：realProps['系统分类'] / mep_system_classification，空→'未分系统'",
          "② 二级系统类型：realProps['系统类型'] / mep_system_type，'$'/空→'未分类型'（末级，点击框选整组）",
          "③ 着色同源：系统类型/分类按长度降序匹配标准色（v3.7.2 近似别名表见下）"
        ],
        rules: "一级按分类排序（'未分系统'置底）；二级按系统类型 localeCompare(zh-CN) 排序",
        well_link: "筛选出部分系统时（如仅勾「污水」），含「可见性」组的管井按『可见性勾选项 ∩ 当前可见系统对应的专业』有交集才显示，与自身系统类型分组无关；未筛选时按原勾选显隐。",
        alias_colors: "SYSTEM_ALIASES（inject_props.py）：采暖热水回水→市政高温热水回水管 RGB(255,204,153)；采暖热水供水→市政高温热水供水管 RGB(255,204,51)"
      },
      floor: {
        name: "楼层",
        structure: "全部 → 楼层 → 系统分类 → 系统类型（末级不展开到构件；v3.11.0 增「全部」）",
        priority: [
          "① 一级楼层：真实标高 realFloor() → 名称正则(B\\d+/\\d+F/F\\d+/Level\\d+) → 包围盒/层高 → 1F",
          "② 二级系统分类：realProps['系统分类'] / mep_system_classification，空→'未分系统'",
          "③ 三级系统类型：realProps['系统类型'] / mep_system_type，'$'/空→'未分类型'（末级，点击框选整组）"
        ],
        rules: "floorKeySort：字母前缀相同则按数字升序（B1<B2<F1<F2）；「估算层高」滑块仅在本页签显示，只对无标高且无楼层名的构件按包围盒高度÷层高实时估算",
        well_link: "本页签同样含系统分类/系统类型层级：筛选出部分系统（如仅勾某系统的「污水」）时，含「可见性」组的管井按『可见性勾选项 ∩ 当前可见系统对应的专业』有交集才显示；只按楼层勾选、系统全部可见时不触发联动。"
      }
    },
    // 供开发人员调用的辅助函数
    api: {
      get: "window.BIMGO_TREE_LOGIC.tabs[mode]  // mode: family|discipline|system|floor|default",
      detect: "构件树构建入口 buildComponentTree(root, mode)；取值函数 detectFamilyCategory/detectDiscipline/detectSystem/detectFloor",
      source_of: "node.userData.dimSource = {family:'revit'|'inferred', disc:..., floor:...}",
      well_link: "v3.32.1 管井可见性联动：applyWellVisibilityLink()（applyVisibility 调用；discipline / system / floor 三个含系统分类的页签生效，family 不联动）；专业映射见 WELL_TYPE_RULES / WELL_PREFIX_RULES"
    }
  };
  window.BIMGO_TREE_LOGIC = TREE_LOGIC;

  function renderTreeLogic() {
    var body = $('treeLogicBody');
    if (!body) return;
    var h = [];
    h.push('<div style="background:rgba(79,209,255,.08); border-left:3px solid #4fd1ff; padding:10px 14px; margin-bottom:16px;">' +
      '<b style="color:#9fe6ff;">通用数据源</b><br>' + TREE_LOGIC.common.source + '<br>' +
      '<span style="color:#8aa;">' + TREE_LOGIC.common.note + '</span>' +
      '<div style="margin-top:6px; color:#9fe6ff;"><b>顶层「全部」目录：</b>' + TREE_LOGIC.common.root + '</div></div>');
    var tabOrder = ['default', 'family', 'discipline', 'system', 'floor'];
    tabOrder.forEach(function (key) {
      var t = TREE_LOGIC.tabs[key];
      h.push('<div style="border:1px solid rgba(79,209,255,.2); border-radius:10px; padding:12px 14px; margin-bottom:12px;">');
      h.push('<div style="font-size:14px; font-weight:600; color:#9fe6ff; margin-bottom:6px;">' + t.name + ' <span style="font-size:11px; color:#8aa; font-weight:400;">' + t.structure + '</span></div>');
      h.push('<div style="color:#8aa; margin-bottom:4px;">取值优先级：</div>');
      h.push('<ol style="margin:0 0 8px 18px; padding:0;">' + t.priority.map(function (p) { return '<li>' + p + '</li>'; }).join('') + '</ol>');
      if (t.family_name) h.push('<div><b style="color:#cfe3f0;">族名：</b>' + t.family_name + '</div>');
      h.push('<div style="margin-top:4px;"><b style="color:#cfe3f0;">规则：</b>' + t.rules + '</div>');
      if (t.well_link) h.push('<div style="margin-top:4px; color:#7ee787;"><b>管井联动：</b>' + t.well_link + '</div>');
      if (t.alias_colors) h.push('<div style="margin-top:4px; color:#ffd479;"><b>近似着色别名：</b>' + t.alias_colors + '</div>');
      if (t.caution) h.push('<div style="margin-top:4px; color:#ff9b9b;"><b>注意：</b>' + t.caution + '</div>');
      h.push('</div>');
    });
    h.push('<div style="background:rgba(255,255,255,.04); border-radius:8px; padding:10px 14px; margin-top:6px;">' +
      '<b style="color:#9fe6ff;">开发人员调用</b><br>' +
      '<code style="color:#7ee787;">' + TREE_LOGIC.api.get + '</code><br>' +
      '<code style="color:#7ee787;">' + TREE_LOGIC.api.detect + '</code><br>' +
      '<code style="color:#7ee787;">' + TREE_LOGIC.api.source_of + '</code><br>' +
      '<code style="color:#7ee787;">' + TREE_LOGIC.api.well_link + '</code></div>');
    body.innerHTML = h.join('');
  }

  window.addEventListener('DOMContentLoaded', function () {
    var btn = $('treeLogicBtn'), modal = $('treeLogicModal'), close = $('treeLogicClose');
    if (btn && modal) {
      btn.addEventListener('click', function () {
        renderTreeLogic();
        modal.style.display = 'flex';
      });
      modal.addEventListener('click', function (e) { if (e.target === modal) modal.style.display = 'none'; });
    }
    if (close) close.addEventListener('click', function () { if (modal) modal.style.display = 'none'; });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && modal && modal.style.display !== 'none') modal.style.display = 'none';
    });
  });

  // v3.38.1：?debug=1 时暴露只读诊断句柄（用于自动化验证深度偏移/帧稳定性，正常预览不注册）
  if (/[?&]debug=1/.test(location.search)) {
    window.__BIM_GO_DEBUG__ = {
      get camera() { return camera; },
      get scene() { return scene; },
      get renderer() { return renderer; },
      get controls() { return controls; },
      get model() { return currentModel; },
      get bounds() { return bounds; },
      THREE: THREE,
      renderOnce: function () { syncDepthRange(); renderer.render(scene, camera); },
      findMeshes: function (id) {
        var out = [];
        if (!currentModel) return out;
        currentModel.traverse(function (o) {
          if (o.isMesh && String((o.userData && o.userData.element_id) || '') === String(id)) out.push(o);
        });
        return out;
      }
    };
  }

  // BIM_GO 双页签：与外层工作台的消息桥接
  window.addEventListener('message', function (e) {
    var d = e.data;
    if (!d) return;
    // 工作台顶栏"打开模型/文件夹"转发过来：在本 iframe 内触发文件选择
    if (d.type === 'BIM_GO_OPEN') {
      var input = d.dir ? $('dirInput') : $('fileInput');
      if (input) input.click();
      return;
    }
    if (d.type !== 'BIM_GO_LOAD') return;
    loadFromConverterService(d.job, d.file);
  });
})();
