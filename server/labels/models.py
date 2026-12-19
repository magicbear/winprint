from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..layout import Settings


Dimension = Annotated[float, Field(gt=0, le=3276.7, allow_inf_nan=False)]
Coordinate = Annotated[float, Field(ge=-3276.7, le=3276.7, allow_inf_nan=False)]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Rotation = Literal[0, 90, 180, 270]


class Element(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1, max_length=128)
    x_mm: Coordinate
    y_mm: Coordinate


class Box(Element):
    w_mm: Dimension
    h_mm: Dimension
    rotate: Rotation = 0


class Text(Box):
    type: Literal["text"]
    text: str = Field(max_length=10000)
    font_size_pt: Annotated[float, Field(gt=0, le=1000, allow_inf_nan=False)] = 12
    bold: bool = False
    italic: bool = False
    align: Literal["left", "center", "right"] = "left"
    valign: Literal["top", "middle", "bottom"] = "top"
    color: Color = "#000000"
    font: Literal["sans", "serif", "mono"] = "sans"
    wrap: bool = True
    shrink_to_fit: bool = False


class Barcode(Box):
    type: Literal["barcode"]
    symbology: Literal["code128", "ean13", "ean8", "upca", "code39", "itf"]
    data: str = Field(max_length=4096)
    show_text: bool = True


class QRCode(Box):
    type: Literal["qrcode"]
    data: str = Field(max_length=4096)
    ecc: Literal["L", "M", "Q", "H"] = "M"


class ImageElement(Box):
    type: Literal["image"]
    src: str
    fit: Literal["contain", "cover", "stretch"] = "contain"


class Rectangle(Box):
    type: Literal["rect"]
    stroke_mm: Annotated[float, Field(ge=0, le=3276.7, allow_inf_nan=False)] = 0.3
    stroke: Color = "#000000"
    fill: Color | None = None
    radius_mm: Annotated[float, Field(ge=0, le=3276.7, allow_inf_nan=False)] = 0


class Frame(Box):
    type: Literal["frame"]
    pattern: Literal["scallop", "dots", "stitch", "wave", "hearts", "stars",
                     "flowers", "ticket", "double-round", "hazard", "chevron"]
    size_mm: Annotated[float, Field(ge=2, le=8, allow_inf_nan=False)] = 3
    stroke_mm: Annotated[float, Field(ge=0, le=3276.7, allow_inf_nan=False)] = 0.4
    radius_mm: Annotated[float, Field(ge=0, le=3276.7, allow_inf_nan=False)] = 0
    color: Color = "#000000"
    color2: Color | None = None


class Icon(Box):
    type: Literal["icon"]
    name: Literal["warning", "exclamation", "electric", "hot", "prohibit",
                  "no-touch", "fragile", "this-way-up", "info", "fire",
                  "fish", "cigarette", "dog", "food", "camera", "hand", "walk",
                  "keep-dry", "no-stack", "no-trample", "handle-with-care",
                  "ghs01", "ghs02", "ghs03", "ghs04", "ghs05", "ghs06",
                  "ghs07", "ghs08", "ghs09", "dg-2.1", "dg-3", "dg-6.1",
                  "dg-8", "dg-9", "dg-9a", "cargo-aircraft-only", "lithium-battery"]
    color: Color = "#000000"
    fill: Color | None = None


class Line(Element):
    type: Literal["line"]
    x2_mm: Coordinate
    y2_mm: Coordinate
    stroke_mm: Dimension = 0.3
    stroke: Color = "#000000"


LabelElement = Annotated[Text | Barcode | QRCode | ImageElement | Rectangle | Frame | Icon | Line,
                         Field(discriminator="type")]


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1] = 1
    name: str = Field(min_length=1, max_length=256)
    width_mm: Dimension
    height_mm: Dimension
    dpi: int = Field(default=300, ge=1, le=2400)
    background: Color = "#ffffff"
    elements: list[LabelElement] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def unique_ids(self):
        ids = [element.id for element in self.elements]
        if len(set(ids)) != len(ids):
            raise ValueError("元素 ID 不能重复")
        return self


# 内置模板分类（家庭管理场景），顺序即模板库展示顺序
BUILTIN_CATEGORIES = ("安全警示", "食品", "厨房", "冰箱", "药品", "收纳", "衣物", "家电", "线材", "文件", "绿植宠物", "儿童", "通用")


class BuiltinTemplate(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    id: str = Field(pattern=r"^[a-z0-9-]+$")
    category: Literal[BUILTIN_CATEGORIES]
    description: str = Field(min_length=1)
    recommended_printers: list[str]
    sample_variables: dict[str, Any]
    label: Label


class TemplateInfo(BaseModel):
    id: str
    name: str
    width_mm: float
    height_mm: float
    updated_at: str
    builtin: bool
    category: str | None = None
    description: str | None = None
    recommended_printers: list[str] | None = None
    recommended_printer_names: list[str] | None = None
    sample_variables: dict[str, Any] | None = None


class RenderRequest(BaseModel):
    label: Label | None = None
    template_id: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    scale: Annotated[float | None, Field(gt=0, le=100, allow_inf_nan=False)] = None
    printer: str | None = None
    settings: dict[str, Any] | None = None

    @model_validator(mode="after")
    def select_input(self):
        if (self.template_id is None) == (self.label is None):
            raise ValueError("必须且只能提供 template_id 或 label")
        return self


class LabelSettings(Settings):
    paper_id: int = 0


class LabelRequest(BaseModel):
    printer: str | None = None
    template_id: str | None = None
    label: Label | None = None
    variables: dict[str, Any] | None = None
    records: list[dict[str, Any]] | None = Field(default=None, min_length=1, max_length=1000)
    copies: int | None = Field(default=None, ge=1)
    settings: LabelSettings | None = None
    scale: Annotated[float | None, Field(gt=0, le=100, allow_inf_nan=False)] = None

    model_config = ConfigDict(json_schema_extra={"example": {
        "printer": "标签打印机",
        "label": {"version": 1, "name": "货架标签", "width_mm": 50, "height_mm": 30,
                  "dpi": 300, "background": "#ffffff", "elements": [
                      {"id": "e1", "type": "text", "x_mm": 2, "y_mm": 2,
                       "w_mm": 46, "h_mm": 8, "text": "{{name}}"}]},
        "records": [{"name": "商品甲"}, {"name": "商品乙"}], "copies": 1,
    }, "allOf": [
        {"oneOf": [
            {"required": ["label"], "properties": {"label": {"type": "object"},
                                                      "template_id": {"type": "null"}}},
            {"required": ["template_id"], "properties": {"template_id": {"type": "string"},
                                                            "label": {"type": "null"}}},
        ]},
        {"not": {"required": ["variables", "records"],
                 "properties": {"variables": {"type": "object"}, "records": {"type": "array"}}}},
    ]})

    @model_validator(mode="after")
    def select_input(self):
        if (self.template_id is None) == (self.label is None):
            raise ValueError("必须且只能提供 template_id 或 label")
        if self.variables is not None and self.records is not None:
            raise ValueError("variables 和 records 不能同时提供")
        return self

    def validate_copies(self, maximum: int):
        if self.copies is not None and self.copies > maximum:
            raise ValueError(f"份数最多 {maximum} 份")
        if self.settings is not None:
            self.settings.validate_copies(maximum)


class LabelPrintRequest(LabelRequest):
    printer: str = Field(min_length=1, examples=["标签打印机"])


class LabelRenderRequest(LabelRequest):
    pass


class ErrorResponse(BaseModel):
    detail: str = Field(examples=["请求参数缺失或无效"])
    batch_id: str | None = None
    job_ids: list[str] | None = None
    failed_index: int | None = None
    attempted_index: int | None = None
    attempted_job_id: str | None = None
    items: list[dict[str, str]] | None = None
    job_availability: dict[str, bool] | None = None


class PrintResult(BaseModel):
    job_id: str = Field(examples=["j_0123456789abcdef0123456789abcdef"])
    status: str = Field(examples=["printing"])


class LabelPrintResult(BaseModel):
    batch_id: str = Field(examples=["b_0123456789abcdef0123456789abcdef"])
    job_ids: list[str] = Field(examples=[["j_0123456789abcdef0123456789abcdef"]])
    records: int = Field(examples=[2])
    sheets: int = Field(examples=[2])
    warnings: list[str] = Field(examples=[["未提供变量：sku"]])
    adjustments: list[dict[str, Any]] = Field(default_factory=list)
    job_availability: dict[str, bool] = Field(description="作业是否仍可通过查询接口获取")


class PrinterInfo(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(examples=["标签打印机"])
    driver: str = ""
    model: str = ""
    default: bool = Field(examples=[True])
    status: str = Field(examples=["ready"])
    location: str = ""
    comment: str = ""
    jobs: int = 0
    kind: Literal["label", "document"] = "document"


class PaperInfo(BaseModel):
    id: int = Field(examples=[9])
    name: str = Field(examples=["A4"])
    width_mm: float = Field(examples=[210])
    height_mm: float = Field(examples=[297])


class PrinterCapabilities(BaseModel):
    model_config = ConfigDict(extra="allow")
    papers: list[PaperInfo]
    bins: list[dict[str, Any]]
    duplex: bool = Field(examples=[False])
    color: bool = Field(examples=[True])
    resolutions: list[tuple[int, int]] = Field(examples=[[[300, 300]]])
    max_copies: int = Field(examples=[10])
    media_types: list[dict[str, Any]]
    defaults: dict[str, Any]


class JobInfo(BaseModel):
    job_id: str = Field(examples=["j_0123456789abcdef0123456789abcdef"])
    file_name: str = Field(examples=["货架标签"])
    printer: str = Field(examples=["标签打印机"])
    pages: int = Field(examples=[1])
    submitted_at: str = Field(examples=["2026-01-01T10:00:00+00:00"])
    status: str = Field(examples=["printing"])
    error: str | None = None


class CancelResult(BaseModel):
    ok: bool = Field(examples=[True])
