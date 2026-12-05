# GameToBlend

Unity-ийн зөвшөөрөлтэй asset-уудыг Blender дээр засварлах сан болгон гаргах локал хэрэгсэл. UnityPy нь эх өгөгдөл болон serialized file + PathID холбоосыг уншина. Blender нь asset бүрийг нэг `.blend` файл болгож, хадгалсан файлаа дахин нээж баталгаажуулна.

## Linux дээр эхлэх

`/workspace/3d` нь checkout-ийн жишээ зам. Repo-оо өөр хавтсанд татсан бол тэр замаа ашиглана. Тоглоомын эх файлыг repo-оос авахгүй; зөвшөөрөлтэй эхийнхээ замыг локал дээр заана.

```bash
cd /workspace/3d    # Жишээ: clone хийсэн хавтас
./bin/setup
./bin/gametoblend gui
```

GUI-г Linux desktop эсвэл VM-ийн график терминалаас ажиллуулна. Unity-ийн build-ийн data хавтас эсвэл bundle файл, гаралтын хавтас, ашиглах зөвшөөрлийн тэмдэглэлээ оруул. Хүсвэл asset нэрээр шүүж, AssetStudio FBX экспортыг идэвхжүүл. Гарсан мөр дээр давхар дарахад файл эсвэл тайлан нээгдэнэ.

Терминалаас ажиллуулах жишээ.

```bash
./bin/gametoblend analyze "/path/to/Game_Data"
./bin/gametoblend run "/path/to/Game_Data" \
  --permission-note "Миний Unity төсөл" \
  --name MyGame
./bin/gametoblend history
```

`--only Beacon` нь asset-ийн нэр болон Unity container path-аар шүүнэ. Mesh, clip эсвэл child GameObject таарвал түүнийг эзэмшдэг эх hierarchy хамт шалгагдана. Нэг хавтсанд compiled bundle болон `.unitypackage` байвал хоёр адаптер ажиллана. Нэг bundle файлыг сонгоход хажуугийн Unity файлуудын dependency-г уншина. `--recovery` нь AssetStudioMod-ын FBX, texture хувилбаруудыг `HOLD/AssetStudio`-д нэмнэ. Checkout-оос ажиллуулахад үндсэн гаралт `output/<game>/<run>/` дотор үүснэ. `--output`-оор өөр хавтас сонгож болно.

## Бэлэн сан

| Төлөв | Үр дүн |
| --- | --- |
| READY | Засварлах `.blend`, packed texture, preview, Asset Browser catalog, эхийн холбоос, QA |
| PREVIEW | Ойролцоо material эсвэл FBX-ээс хөрвүүлсэн засварлах `.blend` ба хийсэн шалгалтын тайлан |
| FILE | PNG texture/sprite, RGBAHalf-ийн EXR, `.unitypackage`-ийн эх зураг эсвэл эх audio/font формат. Ижил байттай payload нэг файлд хадгалагдана |
| INDEXED | Эхийн material болон холбоосын бүртгэл |
| HOLD | Дутуу холбоос, танигдаагүй формат, дэмжигдээгүй шинж эсвэл QA алдааны JSON тайлан |

Blender-ийн **Edit → Preferences → File Paths → Asset Libraries** хэсэгт `blender_assets.cats.txt` байгаа run хавтсыг нэм. Каталог дотор asset бүр Collection хэлбэрээр харагдана. `asset_index.json` нь файл, SHA-256, engine хувилбар, эх PathID, dependency холбоос, шалгалтын үр дүнг харуулна. `HOLD` мөр бүрийн шалтгаан болон харгалзах логийг индексээс харж болно.

Asset Browser-ийн thumbnail нь Workbench-ийн geometry болон texture дүрслэл. Индекс үүнийг `preview_kind` талбарт бичнэ. Shader-ийн metallic, roughness, гэрэл болон бусад тохиргоог Blender-ийн Material Preview эсвэл Rendered горимд харж болно.

Дэмжигдсэн Action-ийг тоглуулахдаа **NLA Editor** дээр тухайн clip-ийн нэртэй strip-үүдийг unmute хийнэ. Нэг clip хэд хэдэн Transform болон shape key удирдаж байвал ижил нэртэй strip-үүдийг хамтад нь unmute хийнэ. Asset эх pose, нүүрний эх жинтэйгээ нээгдэнэ. Legacy `ClampForever` strip сүүлийн pose-оо үргэлжлүүлэн барина.

Давталттай strip scene-ийн 1-р frame-ээс эхэлж, Blender-ийн frame-ийн дээд хязгаар хүртэл clip-ийн үеээр давтана. Тухайн Action-ийг шууд засахад эхний key нь 0-р frame дээр байна. Scene-ийн playback хүрээг сунгаад гурав дахь болон дараагийн мөчлөгийг үзэж болно.

## Эхний хувилбарын хамрах хүрээ

- Unity-ийн стандарт compiled bundle болон serialized asset файл. Нэг файл сонгоход зэргэлдээ Unity файл, resource-оос хамаарлыг хайна.
- Триангуляц хийж болох mesh, UV давхаргууд, source pivot, hierarchy, vertex normal, color болон tangent. Opaque Standard, Unlit, URP-ийн дэмжигдсэн shader тохиргоог Blender node болгон хөрвүүлж, эх shader нэр болон properties-ийг хадгална.
- Эх bind pose, bone холбоос, дөрөв хүртэлх жинтэй skin. Дэмжигдсэн Legacy болон packed clip-ийн Transform, blend shape сувгийг эх замаар нь Action-д холбоод тоглуулж шалгана. Blend shape-ийн normal эсвэл tangent delta байвал байрлалын хөрвүүлэлтийг `PREVIEW` гэж тэмдэглэнэ. Bone pointer, bind pose, bone hash, root hash, skin weight/index болон variable influence огт байхгүй боловч blend shape-тай SkinnedMeshRenderer-ийг эхийн shape key, жин ба Action-тай нь, зохиомол armature үүсгэхгүйгээр хөрвүүлнэ. Зөрүүтэй bone evidence нь HOLD.
- Local-space, Transform дагасан энгийн LineRenderer-ийн өргөн, өнгө, материалыг шалгана. Unity simulation шаардсан particle, хөдөлгөөний түүх шаардсан trail, camera-facing line-ийн эх тохиргоо ба шалтгааныг `HOLD` тайланд хадгална.
- GameObject-ийн эхийн өөрийн болон удамшсан active төлөв, Renderer-ийн enabled төлөвийг тусдаа хадгалж, дахин нээсэн .blend дээр эхтэй тулгана. Энгийн non-deforming renderer-ийн тогтмол visibility-г viewport болон render-д хадгална. Энгийн static mesh-ийн child GameObject дээрх эхийн CRC-аар батлагдсан binary activation clip нь render visibility болон Geometry Nodes-оор харагдах геометрийг удирдана. Эдгээрийг frame бүрийн өөрчлөлтийн зааг, завсрын утга болон loop дээр дахин нээж шалгана. Unity runtime-ийн бусад activation үйлдэл баталгаажаагүй тул PREVIEW; root, skinned, morph, effect activation болон анхнаасаа харагдах mesh-гүй тохиолдол HOLD хэвээр.
- Legacy quaternion-ийн unit, same-hemisphere, zero-tangent source curve-ийг Action болгон хадгалж, Blender дээр append хийсний дараа key болон rotation matrix-ийг шалгана. Unity runtime interpolation тусад нь батлагдаагүй тул PREVIEW; sign discontinuity болон nonzero tangent нь HOLD. Root motion, Unity event callback, танигдаагүй animation binding, static batching, эвдэрсэн dependency нь `HOLD`-д орно. SpriteAtlas-ийн эхийн холбоос, texture болон тайрагдаагүй/эргүүлээгүй бүтэн тэгш өнцөгт хэсэг нь батлагдсан тохиолдолд PNG гарна; бусад atlas хувилбар `HOLD` хэвээр. Unreal, Godot, Source танигдсан тохиолдолд адаптер шаардах тайлан гарна.

SQLite сан `learning/experience.db` дотор Unity хувилбар, asset-ийн шинж, toolchain, аргын үр дүн болон алдааг хадгална. Дараагийн ижил шинжтэй asset дээр өмнө ажилласан аргыг түрүүлж туршина. Production-д ашиглах нэмэлт аргыг шалгахдаа `.venv/bin/python -m tests.qualify` ажиллуулна. Энэ команд бодит Blender round-trip тестээр баталгаажсан аргыг тухайн кодын revision, Blender болон UnityPy хувилбарт бүртгэнэ.

Задлалт болон Blender worker нь сүлжээгүй bubblewrap орчинд ажиллана. Worker эх хавтсыг read-only горимоор уншина. `tools`, `index`, `run` нь worker-ийн тусгаарлалтыг эхэнд нь шалгана. History DB нээгдэхгүй бол хөрвүүлэлт үндсэн recipe-ээр үргэлжилж, тайланд шалтгааныг бичнэ. `--db`-ээр өөр SQLite файл сонгож болно. Зөвшөөрлийн тэмдэглэл нь тухайн run-ийн provenance-д хадгалагдана.

## Жишээ ба суулгасан хэрэгсэл

```bash
.venv/bin/python -m tests.fixture examples/Beacon
./bin/gametoblend run examples/Beacon --name BeaconDemo \
  --permission-note "GameToBlend-ийн өөрийн жишээ" --recovery
```

Энэ жишээ хоёр `.blend`, PNG, WAV болон дутуу texture-тэй нэг `HOLD` тайлан үүсгэнэ. WAV-ийн alias индексэд бүртгэгдэнэ. Жишээ bundle, texture, mesh, motion, audio нь `tests/fixture.py`-ээр үүсдэг.

Одоогийн шалгалтын суурь нь **Blender 5.3.0** (Linux x86-64) ба UnityPy 1.25.4. Хуучин Blender хувилбар дээр зарим хөрвүүлэлт ажиллаж болох ч 4.3 буюу 4.3.2-оос эхлээд бүгд дэмжинэ гэсэн баталгаа биш. Blender-ийг `PATH` дээр тавих эсвэл бүтэн замыг `GAMETOBLEND_BLENDER`-ээр заана. `./bin/gametoblend tools` нь суусан хэрэгсэл, Blender хувилбар болон worker-ийн тусгаарлалтыг шалгана.

Linux x86-64 дээр Python 3.11+, uv, Blender, bubblewrap хэрэгтэй. `./bin/setup` нь Python dependency-г суулгана. AssetStudioMod v0.20.0 (нэмэлт FBX/texture recovery) болон AssetRipper 2.0.0 (Unity project-ийг тусад нь шинжлэх) хэрэгтэй бол `./bin/setup --unity-tools` ажиллуулна. `/workspace/tools` бол VM-ийн жишээ, мөн анхдагч зам; өөр байршлыг `GAMETOBLEND_TOOLS`-оор зааж болно. Жишээ нь `/workspace/tools/assetstudio --help`, `/workspace/tools/assetripper`. Суулгасан CLI нь анхдагч гаралтыг XDG data, history DB-г XDG state хавтаст хадгална.

.unitypackage архивын хязгаар: нэг payload 512 MiB, нийт payload 4 GiB, санах ойд буферлэх текст 128 MiB, нийт tar header 200,000. Tar metadata-д тусдаа хязгаар үйлчилнэ; sparse TAR дэмжихгүй. Хэтэрвэл архивыг хөрвүүлэхгүй, шалтгааныг тайланд гаргана.

### Тест

```bash
export GAMETOBLEND_BLENDER=/path/to/blender
./bin/gametoblend tools
.venv/bin/python -m pytest -ra
```

GitHub Actions дээр албан ёсны Blender 5.3.0-ийн SHA-256-г шалгасны дараа жишээ fixture-үүдээр тест ажиллуулна. Тестэд тоглоомын эх файл, AssetStudioMod эсвэл AssetRipper шаардахгүй. Bubblewrap ажиллахгүй бол тусгаарлалтгүй үргэлжлүүлэхгүй; Linux runner-ийн user болон network namespace тохиргоог шалгана.

Emission-ийн пиксел, өндөр нарийвчлалтай texture, FPS өөрчлөгдөхөд rig ба нүүрний хөдөлгөөнийг хэмжих тестүүд болон локал тоглоом дээр давтах командуудыг нэг дор оруулав. [Blender дээр эхтэй тулгах заавар](docs/fidelity-audit.md)

[AssetStudioMod](https://github.com/aelurum/AssetStudioMod) · [AssetRipper](https://github.com/AssetRipper/AssetRipper) · [UnityPy](https://github.com/K0lb3/UnityPy)

## Эх файлын индекс

`./bin/gametoblend index /path/to/Game_Data > source-index.json` нь файл хөрвүүлэхээс өмнө asset, dependency болон AnimationClip ID-ийн холбоосыг шалгана. `SOURCE_PASS` нь эхийн шалгалт давсныг заана. `diagnostics` талбарт асуудлын шалтгаан, тохирох tool болон дараагийн шалгалт бий. Индексийн зөвлөмжийг одоогоор тогтмол дүрмээр гаргадаг.

Unity `LODGroup`-ийн renderer холбоос, түвшний дараалал, дэлгэцийн босго `asset_index.json` болон `.blend`-ийн `unity_lod_groups` талбарт хадгалагдана. Идэвхтэй group-ийн 0-р түвшний renderer анх харагдах бөгөөд бусад түвшний mesh-ийг Outliner-оос нээж засварлаж болно. Unity-ийн камерын шилжилт ба cross-fade баталгаажаагүй тул гаралт `PREVIEW` төлөвтэй байна.

LODGroup нь Particle, Trail эсвэл Line renderer-тэй холбогдсон бол гаралт `HOLD` хэвээр байна. Индекс болон HOLD тайланд холбоотой renderer-ийн PathID, LOD түвшин, дэлгэцийн босгыг хадгална. Unity-ийн effect тоглолт баталгаажаагүй тул `.blend` гаргахгүй. TrailRenderer-ийн `source_emitter` нь эх файлын Transform, эцэг Transform, local байрлал/эргэлт/хэмжээг, `source_renderer_settings` нь зурах дараалал ба сүүдрийн тохиргоог хадгална. Энэ нь тоглолтын үеийн зам биш.

Synthetic шалгалт (өөрийн game asset ашиглахгүй):

    GAMETOBLEND_BLENDER=/path/to/blender python -m pytest -q tests/test_lod.py -k 'effect_lod_holds or synthetic_lod_worker'

Энэ шалгалт Particle/Trail HOLD тайланг болон mesh-only control-ийн Blender reopen/append-ийг тусад нь шалгана. Bubblewrap болон Unity runtime playback-ийг энэ шалгалт батлахгүй.

Unity `Light` компоненттой бол индекс, `HOLD` тайланд эзэн, PathID, төрөл, өнгө, эхийн intensity/range ба идэвхтэй төлвийг хадгална. Unity гэрлийн хүч болон ажиллах үеийн асаах/унтраах төлвийг Blender-тэй тулгаагүй тул гэрлийг хаяж `PASS` гэж тэмдэглэхгүй.

Хөрвүүлэлт өөр шалтгаанаар `HOLD` болсон ч эхтэй нь холбож уншсан Action-уудыг `source_actions` талбараас харж болно. Энэ нь clip болон эзэмшигчийн PathID, хөдөлгөх объектыг, `m_IsActive` төлөв солигдох хугацааг эхээс нь харуулна. Loop cycle offset эсвэл pose blending-ийн улмаас `HOLD` болсон packed clip-ийн эх холбоос батлагдвал эх scalar curve-ийг эхлэл, дунд, төгсгөлд уншсан утгыг `authored_samples` талбарт, runtime шалгаагүйг `playback_validation: not_run` гэж тусад нь тэмдэглэнэ. Animator-ийн root Transform дээрх ганц packed local Euler суваг эхээс батлагдвал generic root motion-той clip дээр мөн ийм эхийн дээж хадгална. Хэрэв MeshRenderer-ийн зарим суваг тайлагдаагүй бол зөвхөн эх attribute ID болон батлагдсан сувгийн тоог харуулна; гэрэл асах, унтрах утга гэж таахгүй. Энэ нь Blender эсвэл Unity дээр тоглуулж, runtime root motion-ийг баталгаажуулсан гэсэн үг биш.

## Ойролцоо material

GUI дээр **Ойролцоо material** сонгох эсвэл CLI-д `--material-preview` нэмнэ. Эх файлын танигдах өнгө, base texture, metallic болон smoothness-ийг Blender-ийн Principled BSDF-д холбоно. Ойролцоолсон файл `PREVIEW/`-д хадгалагдаж, `asset_index.json`-д ашигласан болон холбоогүй texture slot-ууд бичигдэнэ. `_Color_Tint`, `_ColorTint`, `_Base_Texture` зэрэг property-г танина. Эх tint-тэй emission-ийг Principled BSDF-д өөрийн UV scale, offset, strength-аар холбоно. Дэмжигдсэн Standard болон URP Lit cutout нь эхийн tint alpha, texture alpha, cutoff-ийг ашиглана. Шалгагдаагүй opacity горимыг material-ийн `PREVIEW` тайланд бичнэ. `WzCoreWar`-ийн property төрөл эх shader-ээс батлагдаагүй бол хуучин Standard өнгө, emission-ийг таахгүй, `HOLD` гэж тэмдэглэнэ.


## Unity editor package ба FBX

Unity-ээс экспортолсон `.unitypackage` доторх material, shader, texture-г GUID-аар индексжүүлнэ. Багц дотор FBX байвал шууд уншина. Тусдаа FBX-үүдтэй бол GUI дээр **SourceFiles (unitypackage)** хавтсыг сонго.

```bash
./bin/gametoblend index MyPack.unitypackage --source-files ./SourceFiles --material-preview
./bin/gametoblend run MyPack.unitypackage --source-files ./SourceFiles \
  --permission-note "Миний asset багц" --material-preview
```

Материалын дарааллыг `MaterialList.txt` дэх prefab болон mesh нэр, slot-ын дарааллаар онооно. Жагсаалтын mesh бүр нэг FBX mesh-тэй таарна. Нэр дэх хаалтыг хадгалж, texture-ийн нэрээр батлагдсан тайлбар болон `Uses custom shader` тэмдэглэлийг ялгана. Жагсаалтад ороогүй FBX mesh-ийн хувьд багцын material-тай эх нэрээр нь тулгана. `asset_index.json` дотор mesh бүрийн оноосон GUID, эх texture slot, ашигласан tint болон emission property харагдана. Таараагүй mesh, дутуу texture GUID, батлагдаагүй Texture2D FileID, давхардсан material нэр эсвэл зөрсөн slot-ын тоо `HOLD` шалтгаан болно. Эх зургуудыг байтаар нь хадгална. Материалд зураг холбоход TextureImporter-ийн мета өгөгдлийг шалгана.

Blender эхлээд FBX-ийг импортлоод material-уудыг холбоно. Хадгалсан `.blend`-ийг дахин нээж mesh, transform/pivot, UV, bone, weight, Action keyframe болон material slot импортын үед байснаараа хадгалагдсан эсэхийг шалгана. Эдгээрийг Unity доторх prefab харагдацтай тулгахад тухайн төслийн нэмэлт өгөгдөл хэрэгтэй тул FBX гаралт `PREVIEW` төлөвтэй.

Энэ хэрэгжүүлэлтэд Synty Unity-to-Godot Converter-ийн GUID-аар dependency тогтоох, prefab дотор material slot-ын дарааллыг хадгалах, tint ба emission property-г тус тусад нь оноох аргыг ашигласан. Shader нэр болон property-г эх өгөгдлөөс авдаг. Blender-ийн node урсгал дээр өөрийн хэрэгжүүлэлт ашигласан. [Судалсан хувилбар](https://github.com/DeniedWorks/synty-godot-converter/tree/e58a4b87ea3f5b6847c7ac8b14909f03a65adfed)


## Normal болон гялбааны зураг

`--material-preview` горимд дараах тохиргоог эх материал болон texture-ийн тохиргооноос уншина.

- **Normal map.** `.unitypackage`-ийн `TextureImporter` tangent-space normal зураг заасан үед Blender-ийн `Normal Map` node-д Non-Color байдлаар холбоно. `flipGreenChannel` байвал G сувгийг эргүүлнэ. Height map-аас normal үүсгэдэг тохиргоо болон compiled normal-ийн swizzle нь индексэд шалгах зүйлээр гарна. [Unity-ийн normal map тохиргоо](https://docs.unity3d.com/Manual/texture-type-normal-map.html)
- **Металл, гялбаа.** Standard болон URP Lit-ийн баталгаатай shader variant дээр `_MetallicGlossMap`-ийн R сувгийг Metallic-д холбоно. Roughness нь `1 − alpha × scale`. Сонгогдсон variant-аас хамаарч alpha нь packed map эсвэл base texture-ээс ирнэ. Standard `_GlossMapScale`, URP Lit `_Smoothness` хэрэглэнэ. [Unity Standard Metallic](https://docs.unity3d.com/Manual/StandardShaderMaterialParameterMetallic.html) · [URP Lit-ийн эх код](https://github.com/Unity-Technologies/Graphics/blob/2022.3/staging/Packages/com.unity.render-pipelines.universal/Shaders/LitInput.hlsl)
- **Texture importer.** `.meta`-ийн `mipmaps.sRGBTexture` болон хуучин байрлал дахь `sRGBTexture`-ийг уншина. GUID-ийн эхний тэгүүд, material-ийн нэр хадгалагдана. Давтагдсан YAML property `HOLD` тайлбартай гарна.

### Харьцуулсан хэрэгслүүд

| Repo | Шалгасан хэсэг |
| --- | --- |
| [Unitypackage Importer](https://github.com/utagestudio/unitypackage_loader/tree/ae93f43bb4a533725e8cd14a90fce839d4f2aeda) | Standard, URP болон TextureImporter-ийн дүрэм. Хоёр shader-ийн жишээн дээр texture slot, alpha-ийн эх, scale, scalar утгуудыг тулгасан. |
| [unitypackage_godot](https://github.com/barcoderdev/unitypackage_godot/tree/63ca781aff8ff3ab94c32f7f114fea6249e07f2b) | GUID болон fileID холбоос, Godot material-ийн хэрэглээ. Судалсан хувилбарт normal map ба smoothness-ийн зарим тохиргоо хоосон үлддэг. |
| [Unity Asset Extractor](https://github.com/Sunberry95/Unity-Asset-Extractor/tree/85cc7c3b6c83e47a2331fbd32eb22eae9d6cb9b9) | GUID, pathname болон файл гаргах бүтэц. GameToBlend-ийн material node ба Blender QA-д тусдаа хэрэгжүүлэлт ашиглана. |

- PREVIEW material-ийн баталгаажаагүй texture slot-уудыг shader input руу таамгаар холбохгүй. Эхийн pointer-оор олдсон decoded зураг, UV scale/offset, alpha channel-ийг тусдаа unconnected texture node-д pack хийнэ. Олдохгүй slot болон шалтгааныг material approximation-д бүртгэнэ.

## Хэсэгчилсэн preview ба оношлогоо

- `--material-preview` нь тусгаарлагдсан, статик `ShadowPlane`-ийн unsupported AO renderer-ийг зөвхөн эх холбоосууд нь аюулгүй үед орхино. Хассан GameObject, MeshRenderer PathID ба шалтгаан `PREVIEW` тайланд байна. Runtime холбоос, skin, animation эсвэл LOD тодорхойгүй үед `HOLD` хэвээр.
- Нэг Animator дээр зөв холбогдсон Action болон огт таарахгүй packed Transform clip хамт байвал зөв Action-ийг гаргаж, нөгөөг `omitted_source_actions`-д тэмдэглэнэ. Хэсэгчлэн таарсан, зөрчилтэй эсвэл runtime-only clip-ийг таамаглахгүй.
- FBX Action-ийн source frame origin-ийг хадгална. `fbx_timing` нь frame range ба FPS-ийг хадгална. Fractional FPS эсвэл бусад exporter-ийн бүх playback баталгаажаагүй.
- Unity-ийн serialized flag-аар танигдсан streamed scene bundle болон `--only` match-ийг тогтоох боломжгүй уншилтын алдаа `input_diagnostics`-д бичигдэнэ. Эдгээр нь баталгаатай хөрвүүлсэн asset биш.
- `--recovery` нь AssetStudioMod-ийн log болон `HOLD/assetstudio-recovery.json`-ийг хадгална. FBX үүссэн эсвэл tool exit 0 болсон нь rig/geometry/Action зөв гэсэн үг биш.
- Recipe qualification нь Blender build, Python болон ашигласан decoder-ийн хувилбараар тусдаа. Орчин солигдвол хуучин qualification-ийг дахин ашиглахгүй.

## Оруулах болон нийтлэх үеийн шалгалт

- Native Unity Action-тай Collection-ийг өөр FPS-тэй scene-д Append хийсэн бол [Source хугацааг тааруулах заавар](docs/native-collection-retime.md)-ыг дагана. Blender өөрөө frame-ийг секундээр хөрвүүлдэггүй. Энэ үйлдэл тусдаа суулгах, гараар дуудах add-on; `.blend` дотор автоматаар ажиллах код агуулаагүй.
- FBX-ийн эхний Action идэвхтэй хэвээр. Эзэмшигч нь батлагдсан нэмэлт take-ууд Collection-ийн Object эсвэл rig-тэй mute хийсэн NLA track-аар хамт хадгалагдана. Тухайн Action-ийг тусад нь тоглуулахдаа идэвхтэй Action-ийг салгаад, сонгосон track-аа unmute хийнэ. Эзэмшигч нь батлагдахгүй Action-ийг таамгаар холбохгүй.
- Unity-ийн 3D/4D UV сувгийн XY нь UV layer, Z/W нь `UVn_Z` / `UVn_W` float mesh attribute байна. Эх хэлбэрийг бүрэн хэмжиж хадгалах боломжгүй бол тухайн сувгийг нэрлэн `HOLD` тайлагнана.
- `ShadowsOnly` renderer камерын харагдац болон сүүдрийг хамтад нь батлах mapping байхгүй тул `HOLD`. Унтраалттай skinned renderer-ийн rig, skin weights, Action-ийг хадгалж, viewport/render-д харагдуулахгүй.
- `.unitypackage` доторх FBX ба `SourceFiles` дахь нэмэлт FBX-ийг хамтад нь индексжүүлнэ. Ижил нэртэй өөр payload эсвэл өөр материалын холболтыг зөрчил гэж мэдээлнэ.
- `.blend`, preview PNG хоёул Blender-ийн баталгаажуулсан SHA-256-тай таарч байж нийтлэгдэнэ. GUI-ийн `INPUT` мөр нь эх файлын оношлогоо бөгөөд READY/HOLD asset тоонд орохгүй. GUI ажиллуулахад Python Tk шаардлагатай.

## Лиценз

GameToBlend-ийн код, баримт бичиг [MIT лицензтэй](LICENSE). Тусдаа `Source` репо,
гуравдагч талын тоглоомын asset болон ажиллуулах нэмэлт tool-д энэ лиценз
хамаарахгүй. Хөрвүүлэх эх файлаа ашиглах, түгээх эрхийг тусад нь шалгана.
