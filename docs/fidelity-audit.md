# Blender дээр эх өгөгдөлтэй тулгах шалгалт

Repo-ийн үндсэн хавтсаас ажиллуулна. Тестүүд өөрсдөө жижиг UnityFS bundle үүсгэнэ. Локал шалгалтын орчинд Blender 5.3.0, UnityPy 1.25.4, Pillow 13.0.0 ашигласан.

```bash
./bin/setup
export GAMETOBLEND_BLENDER=/path/to/blender
./bin/gametoblend tools
.venv/bin/python -m pytest -q tests/test_albedo_channels.py tests/test_fidelity_audit.py
```

| Шалгалт | Юуг хэмждэг вэ |
| --- | --- |
| Standard ба URP Lit emission | Нэг texture-ийг base болон emission-д давхар ашиглах, мөн emission-д тусдаа texture өгөх хоёр тохиолдол. Ижил `.blend`-ийг нээж, дараа нь хоосон scene-д зөвхөн Collection-ийг Append хийнэ. Packed RGBA-г эхийн бүх пикселтэй тулгана. Материалын emission салааг шууд рендерлэхэд alpha 0, 128, 255 гурвууланд RGB (181, 42, 213) гарах ёстой. Суваг тус бүрийн зөвшөөрөх зөрүү 1. |
| Rig ба нүүр нэг Action дээр | Хоёр export recipe-ээр `Animated Calibration`-ийг хөрвүүлж, Collection-ийг Append хийнэ. F3-ийн FPS тохируулах үйлдлийг 23.976 (24/1.001), 24, 30, 60 FPS-д ажиллуулна. Ясны холбоос, bind position, 55/45 жин, дараа нь 0, 0.25, 0.5, 2.5 секундэд үеийн байрлал ба нүүрний жинг эхтэй тулгана. 0.5 ба 2.5 секундэд эцсийн mesh-ийн 30-р оройн координат (−0.15, −0.025, 1.34) байх ёстой. [Blender дотор F3 ашиглах заавар](native-collection-retime.md) |
| Өндөр нарийвчлалтай texture | Шугаман орон зайд хоёр өөр мөрийн RGBA утгыг bundle-д бичнэ. Файлыг нээсний дараа texture packed эсэх, мөрийн чиглэл, сувгийн утгыг шалгана. `RGBAHalf` нь ажилладаг хяналтын жишээ. `RGBAFloat` нь сөрөг, 1-ээс их, half руу буулгахад алдагдах утгатай. `RGBA64` нь зэргэлдээ 32768 ба 32769-ийг 65535-д хуваасны дараа ялгаж хадгалах ёстой. Абсолют хүлцэл 0.0000001. |

Unity Standard ба URP Lit хоёулаа emission map-ийн RGB-г emission өнгөөр үржүүлдэг. `0776c4c` дээр alpha 128-д (90, 21, 106), alpha 0-д (0, 0, 0) хэмжигдсэн. `22ef217` дээр ижил шалгалтаар гурван alpha-д өнгө нь (181, 42, 213) гарсан. [Standard-ийн shader](https://github.com/TwoTailsGames/Unity-Built-in-Shaders/blob/6a63f93bc1f20ce6cd47f981c7494e8328915621/CGIncludes/UnityStandardInput.cginc#L198) · [URP Lit-ийн дуудлага](https://github.com/Unity-Technologies/Graphics/blob/03ca85dffdde4b7bc1d6870074e6f5ff9f0352a3/Packages/com.unity.render-pipelines.universal/Shaders/LitInput.hlsl#L269) · [URP-ийн пиксел уншилт](https://github.com/Unity-Technologies/Graphics/blob/03ca85dffdde4b7bc1d6870074e6f5ff9f0352a3/Packages/com.unity.render-pipelines.universal/ShaderLibrary/SurfaceInput.hlsl#L58)

### RGBAFloat ба RGBA64 нарийвчлал

Өмнөх хувилбар UnityPy/Pillow-ийн raw mode дээр алдаа өгч, эдгээр texture Blender-д хүрдэггүй байсан. Шугаман, little-endian, swizzle хийгдээгүй 2D texture-ийн эхний mip-ийг одоо 32 битийн FLOAT OpenEXR болгон pack хийнэ. `RGBAFloat`-ийн сөрөг, 1-ээс их болон half-д тоймлогдох утгууд хадгалагдана. `RGBA64`-ийн 32768 ба 32769 нь Blender-д 0.5000076293945312 ба 0.5000228881835938 гэж тусдаа уншигдана. Өнгө ба alpha тусдаа, файлд дотор нь болон resource-д тусдаа хадгалсан өгөгдлийг шалгана. `RGBAHalf`-ийн өмнөх зам өөрчлөгдөөгүй.

Зөвхөн эхний mip-ийг экспортолно. sRGB, stripped mip, platform swizzle, хэмжээ зөрсөн эсвэл NaN/Infinity бүхий эхний mip-ийг таахгүй, `HOLD` гэж мэдээлнэ. Өмнө гаргасан файлд өөрчлөлт оруулахын тулд дахин экспортлоно.

```bash
.venv/bin/python -m pytest -q tests/test_fidelity_audit.py tests/test_texture_precision.py tests/test_rgba64_decode.py
.venv/bin/python -m pytest -ra
```

### Зөвшөөрөлтэй тоглоом дээр давтах

Эх хадгалагдаж буй компьютер дээр `GAME_SOURCE`-ийг тоглоомын хавтас руу заана. Доорх командууд тухайн commit, индекс, гаралтыг түр хавтаст хамтад нь үлдээнэ. Мөрөөр харьцуулах хэсэгт `jq` ашиглана.

```bash
export GAME_SOURCE=/path/to/authorized/game
audit_dir=$(mktemp -d)
git rev-parse HEAD > "$audit_dir/commit.txt"
./bin/gametoblend index "$GAME_SOURCE" --only plant --material-preview > "$audit_dir/plant.json"
jq '.summary' "$audit_dir/plant.json"
jq -cS '.entries[] | [.source.file, .source.container_chain, .source.path_id, .name, .status,
  (.clip_ids // [] | sort), (.reasons // [] | sort)]' "$audit_dir/plant.json" |
  LC_ALL=C sort > "$audit_dir/plant.rows"
./bin/gametoblend run "$GAME_SOURCE" --only plant --material-preview \
  --output "$audit_dir/library" --db "$audit_dir/history.db" \
  --permission-note 'Local test of authorized input'
echo "$audit_dir"
```

Өмнөх агент 64 bundle дээр `plant` шүүлтээр 37 `SOURCE_PASS`, 8 `HOLD`, 20 `INDEXED` гэж тайлагнасан. Ижил эхийн хуулбар дээр хоёр удаагийн `plant.rows`-ийг `diff -u`-гаар тулгана. Эдгээр тоо индексийн үр дүн. Экспортын `asset_index.json` доторх `READY`, `PREVIEW`, `HOLD` болон тухайн файлын `qa` нь дараагийн шатны үр дүн.

1. **Объект, материал.** Corn, Pumpkin, Tomato зэрэг текстуртай жишээний эх PathID, mesh-ийн тоо, UV, packed texture, pivot-ийг нээсэн болон Append хийсэн файлд тулгана. Камерын төвийг харагдах mesh-ийн хүрээгээр хэмжинэ. Custom shader-ийн дүрсийг дүгнэхэд ижил камер, гэрэл, өнгөний тохируулгатай Unity-ийн жишиг зураг хэрэгтэй.
2. **Дүр, нүүр, FBX.** Дүрийн clip, rig-ийн эзэмшигч, яс, blend shape-ийг эхээс нь тогтоож ижил секундэд pose ба нүүрний жинг үзнэ. Native Action-д дээрх FPS үйлдлийг хэрэглэнэ. FBX-ийн хоёр take хоёулаа зөв rig-ийг хөдөлгөж байгааг шалгах тест тусдаа бий. [FBX Append тест](../tests/test_fbx_append_takes.py)
3. **Гэрэл, сүүдэр, эффект.** Unity-д камер, гэрэл, өнгөний тохиргоо, хугацааг тогтооно. `ShadowsOnly` дээр объект камерын зурагт харагдах эсэх, хүлээн авагч гадаргууд сүүдэр тусах эсэхийг тусад нь хэмжинэ. Particle-д seed, simulation step-ийг тогтоож тоо, байрлал, хэмжээг харьцуулна. Trail-д ижил хөдөлгөөн өгч замын цэг, өргөн, насжилтыг тулгана. Эдгээр runtime харьцуулалтад Unity-ээс авсан жишиг одоогоор шаардлагатай. [Эффектийн одоогийн тест](../tests/test_effects.py) · [Renderer-ийн харагдац](../tests/test_renderer_visibility.py)


### Runtime шалгалтын зааг

- `ShadowsOnly`: жижиг Blender 5.3 fixture-ийг нээх болон Collection Append хийхэд Cycles/Eevee дээр caster харагдаагүй мөртлөө сүүдэр үлдсэн. Ижил тохиргоотой Workbench дээр caster харагдсан. Иймээс converter-ийн `HOLD` хэвээр; нэг renderer дээр ажилласныг бүрэн дэмжлэг гэж үзэхгүй.
- Particle болон Trail-ийн fixture-д source тохиргоо уншигдсан ч хугацаатай particle snapshot, emitter хөдөлгөөн, trail цэгийн түүх bundle-д байхгүй. Иймд аль аль нь `HOLD`; static LineRenderer-ийн ажилладаг зам үүнээс тусдаа.
- Бодит дүрийн pose/Action болон эдгээр эффектийн Unity–Blender харьцуулалт хийхэд ижил эх, камер, хугацаа болон seed-тэй Unity Editor-ийн reference хэрэгтэй. Blender-ийн reopen/Append шалгалт дангаараа тэр харьцуулалтыг орлохгүй.
