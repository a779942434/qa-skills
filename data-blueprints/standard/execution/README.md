# 执行域（execution）

本目录预留给报工等执行过程数据蓝图，例如工单报工、工序报工、设备/人员报工记录。

当前尚无已发布蓝图。新增时应先确认所需上游对象来自 `standard/master-data/` 或 `planning/`，在蓝图步骤中引用已有对象 ID，不把上游主数据复制到本目录。适配器能力建议使用清晰的领域命名，如 `work_report.ensure`、`work_report.submit`。
