"""Node 2 主题家族：相关性聚类、coherence、混合驱动检测。"""

from __future__ import annotations

import numpy as np
import os
from src.got.family_keywords import FAMILY_KEYWORDS
from src.got.schemas import SectorDetail
import logging
from src.got.node2.constants import _build_frame_group

logger = logging.getLogger(__name__)


class ThemeMixin:
    """Node 2 主题家族：相关性聚类、coherence、混合驱动检测。"""

    def _build_theme_families(
        self,
        analyzed: list[SectorDetail],
        sectors_raw: list[dict],
    ) -> list:
        """数据驱动的板块家族聚类（替代硬编码 FAMILY_KEYWORDS 分桶）。

        使用板块最近 N 日收益的**残差相关**矩阵（默认剔除当日截面均值 = 等权市场因子；
        `GOT_FAMILY_CLUSTER_BASIS=raw` 回退历史口径）+ complete linkage（numpy 实现）
        将相关性高的板块自然聚为一族。

        2026-11-03 实证修正：原始收益相关在 A 股长期 0.9+（同涨同跌 beta），
        `raw` 口径下 38 成员簇内 pairwise 相关最小 +0.70 / 中位 +0.92，簇标签没有产业含义；
        取残差后同一批板块中位相关 ≈ -0.05 → 大块自动拆成子簇，而真同族仍保留
        （石油开采/石油 +0.98、白酒/酿酒 +1.00、芯片/半导体 +0.95、创新药/医药 +0.94），
        跨族伪相关被削掉（芯片/军贸概念 0.51→0.14）。

        参考：Boubaker et al. (2022) — 按收益相关性合并行业，Sharpe 0.71→1.16。

        Args:
            analyzed: 已分析的 SectorDetail 列表
            sectors_raw: 原始板块数据（含 K 线）

        Returns: list[ThemeFamily]
        """
        from src.got.schemas import ThemeFamily

        if len(analyzed) < 3:
            return []

        # ── Step 1: 构建收益相关性矩阵 ──
        raw_by_code = {s["code"]: s for s in sectors_raw}
        returns_list = []
        valid_indices = []  # analyzed 中有有效收益数据的索引

        for i, sector in enumerate(analyzed):
            raw = raw_by_code.get(sector.code)
            if not raw or not raw.get("klines") or len(raw["klines"]) < 10:
                returns_list.append(None)
                continue
            closes = [k["close"] for k in raw["klines"] if k.get("close", 0) > 0]
            if len(closes) < 10:
                returns_list.append(None)
                continue
            rets = [(closes[j] - closes[j - 1]) / closes[j - 1]
                    for j in range(1, len(closes)) if closes[j - 1] > 0]
            if len(rets) < 5:
                returns_list.append(None)
                continue
            returns_list.append(rets)
            valid_indices.append(i)

        n_valid = len(valid_indices)
        if n_valid < 3:
            logger.warning("[Node 2] 有效收益数据不足，回退到关键词分组")
            return self._build_theme_families_fallback(analyzed)

        # 对齐收益序列长度（取**最近**窗口：原实现 [:min_len] 在序列不等长时会取到最老的一段）
        min_len = min(len(r) for r in returns_list if r is not None)
        basis = (os.getenv("GOT_FAMILY_CLUSTER_BASIS", "residual") or "").strip().lower()
        if basis not in ("raw", "residual"):
            basis = "residual"
        try:
            window_cap = max(20, int(os.getenv("GOT_FAMILY_CLUSTER_WINDOW", "60")))
        except (TypeError, ValueError):
            window_cap = 60
        window = max(20, min(min_len, window_cap))

        # ── 相关性计算基（2026-11-03 实证修正）──
        # raw   = 原始收益相关（历史实现）：A 股板块间原始相关长期 0.9+（同涨同跌的 beta），
        #         complete linkage@0.65 必然把板块粘成 20-60 成员的大块（10-23 实测 38 成员簇
        #         簇内 pairwise 最小相关 +0.70、中位 +0.92），簇标签对成员没有产业含义。
        # residual = 剔除当日截面均值（等权「市场」因子）后的残差相关：同一批板块残差相关
        #         中位 ≈ -0.05，可分出石油/机器人/医药等真正同步的子簇。默认 residual。
        matrix = np.array([
            list(returns_list[valid_indices[i]])[-window:] for i in range(n_valid)
        ], dtype=float)
        if basis == "residual":
            matrix = matrix - matrix.mean(axis=0, keepdims=True)

        corr_matrix = np.corrcoef(matrix) if n_valid > 1 else np.ones((1, 1))
        corr_matrix = np.nan_to_num(np.atleast_2d(corr_matrix), nan=0.0, posinf=0.0, neginf=0.0)
        np.fill_diagonal(corr_matrix, 1.0)
        logger.info(
            "[Node 2] 家族聚类基=%s, 窗口=%d 日, 有效板块=%d",
            basis, window, n_valid,
        )

        # ── Step 2: 层次聚类（complete linkage，纯 numpy）──
        corr_threshold = 0.65  # 相关性 > 0.65 的板块聚为一族（complete linkage 保守）
        cluster_labels = self._hierarchical_cluster(corr_matrix, corr_threshold)

        # ── Step 2b: 大簇二级切分（2026-11-03）──
        # 一级簇仍偏粗（AI硬件把 芯片/显示/消费电子/算力设施 混成一族）。对大簇在更严阈值下
        # 再聚一次，得到子链（芯片制造 / 显示面板 / 消费电子 / 数据中心·光模块 / 大模型软件）。
        # 只切 ≥SPLIT_MIN 成员的大簇，小簇不动；子簇数量 >1 才采用，否则保留原簇。
        if os.getenv("GOT_FAMILY_CLUSTER_SPLIT", "1") == "1":
            try:
                split_min = max(4, int(os.getenv("GOT_FAMILY_CLUSTER_SPLIT_MIN", "10")))
            except (TypeError, ValueError):
                split_min = 10
            try:
                split_th = float(os.getenv("GOT_FAMILY_CLUSTER_SPLIT_THRESHOLD", "0.88"))
            except (TypeError, ValueError):
                split_th = 0.88
            cluster_labels = self._split_large_clusters(
                corr_matrix, cluster_labels, split_th, split_min,
            )
            logger.info(
                "[Node 2] 大簇二级切分: 阈值 %.2f, 最小簇 %d → %d 簇",
                split_th, split_min, len(set(cluster_labels)),
            )

        # ── Step 3: 计算板块一致性评分（Fix 2）──
        coherence_scores = self._compute_all_coherence(corr_matrix, cluster_labels, n_valid)

        # 写回 SectorDetail
        for vi_idx, analyzed_idx in enumerate(valid_indices):
            analyzed[analyzed_idx].coherence_score = coherence_scores[vi_idx]

        # ── Step 4: 构建家族 ──
        clusters: dict[int, list[int]] = {}
        for vi_idx, label in enumerate(cluster_labels):
            clusters.setdefault(label, []).append(vi_idx)

        # 按簇内最强板块命名（数据驱动，不依赖关键词 frame_group）
        families = []

        for cluster_id, vi_members in sorted(clusters.items()):
            member_sectors = [analyzed[valid_indices[vi]] for vi in vi_members]
            if not member_sectors:
                continue

            # 家族命名：用最强板块的真实名称
            # 清理 null 字符（mootdx 板块名编码问题）
            sorted_members = sorted(
                member_sectors, key=lambda s: s.strength_score, reverse=True,
            )
            top_name = sorted_members[0].name.replace("\x00", "").strip()
            if len(sorted_members) == 1:
                family_name = top_name
            elif len(sorted_members) <= 3:
                names = [s.name.replace("\x00", "").strip() for s in sorted_members[:3]]
                family_name = "/".join(names)
            else:
                family_name = f"{top_name}等{len(sorted_members)}板块"

            # 家族评分（coherence 加权）
            weights = [
                max(coherence_scores[vi], 0.1) if vi in range(n_valid) else 0.5
                for vi in vi_members
            ]
            total_w = sum(weights)
            family_score = sum(
                s.strength_score * w for s, w in zip(member_sectors, weights)
            ) / total_w if total_w > 0 else 0

            # 共振度
            active_count = sum(
                1 for s in member_sectors
                if s.lane_hint in ("mainline", "launch", "cooling", "exhausted")
            )
            family_resonance = active_count / len(member_sectors)

            # 混合驱动检测（Fix 3）
            mixed = self._detect_mixed_drivers(
                vi_members, corr_matrix, corr_threshold,
            )

            # 题材地位判定
            if family_score > 70 and family_resonance > 0.5:
                theme_status = "主线核心"
            elif family_score > 60 and family_resonance > 0.3:
                theme_status = "主线扩散"
            elif family_score > 50:
                theme_status = "独立异动"
            else:
                has_rising = any(
                    m.trend_direction == "increasing" for m in member_sectors
                )
                theme_status = "修复观察" if has_rising else "高位降温"

            if mixed:
                theme_status = f"混合驱动"

            families.append(ThemeFamily(
                family_name=family_name,
                family_score=round(family_score, 1),
                family_resonance=round(family_resonance, 2),
                theme_status=theme_status,
                member_boards=[s.name for s in member_sectors],
                member_count=len(member_sectors),
                mixed_driver=mixed,
            ))

        families.sort(key=lambda f: f.family_score, reverse=True)
        logger.info(
            f"[Node 2] 相关性聚类: {n_valid} 个板块 → {len(families)} 个家族"
            f"（阈值 r>{corr_threshold}）"
        )
        return families

    @classmethod
    def _split_large_clusters(
        cls,
        corr_matrix: np.ndarray,
        labels: list[int],
        threshold: float,
        min_size: int,
    ) -> list[int]:
        """一级簇内二级切分：只对 ≥min_size 的簇在 threshold 下重聚，其余不动。

        返回重排后的连续簇标签。切不出多簇（complete linkage 下全连通）则保留原簇。
        """
        groups: dict[int, list[int]] = {}
        for idx, label in enumerate(labels):
            groups.setdefault(label, []).append(idx)

        final_groups: list[list[int]] = []
        for members in groups.values():
            if len(members) < min_size:
                final_groups.append(members)
                continue
            sub = corr_matrix[np.ix_(members, members)]
            sub_labels = cls._hierarchical_cluster(sub, threshold)
            parts: dict[int, list[int]] = {}
            for local_idx, sub_label in enumerate(sub_labels):
                parts.setdefault(sub_label, []).append(local_idx)
            if len(parts) <= 1:
                final_groups.append(members)
                continue
            final_groups.extend([[members[i] for i in part] for part in parts.values()])

        relabeled = [0] * len(labels)
        for new_label, members in enumerate(final_groups):
            for idx in members:
                relabeled[idx] = new_label
        return relabeled

    @staticmethod
    def _hierarchical_cluster(
        corr_matrix: np.ndarray, threshold: float,
    ) -> list[int]:
        """层次聚类（complete linkage），纯 numpy 实现。

        complete linkage: 两簇距离 = 簇间最小相关性（最弱环节）。
        只有当两簇 ALL 板块对的相关性都 > threshold 时才合并。
        比 average linkage 更保守，避免不相关板块被大簇裹挟。

        Returns:
            每个有效板块的簇标签（0-indexed）。
        """
        n = corr_matrix.shape[0]
        if n == 0:
            return []

        # 初始化：每个板块一个簇
        cluster_boards: dict[int, list[int]] = {i: [i] for i in range(n)}
        next_id = n

        while len(cluster_boards) > 1:
            cluster_ids = sorted(cluster_boards.keys())

            # 找 complete-linkage 相关性最高的簇对
            # complete: min correlation across all pairs (最弱环节)
            best_pair = None
            best_min_corr = -2.0

            for ii in range(len(cluster_ids)):
                for jj in range(ii + 1, len(cluster_ids)):
                    ci, cj = cluster_ids[ii], cluster_ids[jj]
                    min_corr = min(
                        corr_matrix[a, b]
                        for a in cluster_boards[ci]
                        for b in cluster_boards[cj]
                    )
                    if min_corr > best_min_corr:
                        best_min_corr = min_corr
                        best_pair = (ci, cj)

            # 合并后最弱环节低于阈值 → 停止
            if best_min_corr < threshold or best_pair is None:
                break

            # 合并
            ci, cj = best_pair
            new_id = next_id
            next_id += 1
            cluster_boards[new_id] = cluster_boards.pop(ci) + cluster_boards.pop(cj)

        # 生成标签（连续 0-indexed）
        labels = [0] * n
        for new_label, (_, boards) in enumerate(cluster_boards.items()):
            for b in boards:
                labels[b] = new_label

        return labels

    @staticmethod
    def _compute_all_coherence(
        corr_matrix: np.ndarray,
        cluster_labels: list[int],
        n_valid: int,
    ) -> list[float]:
        """计算每个板块的一致性评分。

        一致性 = 该板块与同簇其他板块的平均相关性。
        >0.7: 高一致性（真实主题）
        <0.4: 噪声/混合概念
        """
        scores = []
        for i in range(n_valid):
            same_cluster = [
                j for j in range(n_valid)
                if cluster_labels[j] == cluster_labels[i] and j != i
            ]
            if not same_cluster:
                scores.append(0.5)  # 单板块族 → 中等一致性
            else:
                avg_corr = np.mean([corr_matrix[i, j] for j in same_cluster])
                scores.append(round(float(avg_corr), 3))
        return scores

    @staticmethod
    def _detect_mixed_drivers(
        vi_members: list[int],
        corr_matrix: np.ndarray,
        threshold: float,
    ) -> bool:
        """家族内驱动混合检测。

        对家族内板块计算平均两两相关性。
        若平均相关性 < threshold * 0.6 → 标记为混合驱动。
        """
        if len(vi_members) < 3:
            return False

        corrs = []
        for ii in range(len(vi_members)):
            for jj in range(ii + 1, len(vi_members)):
                corrs.append(corr_matrix[vi_members[ii], vi_members[jj]])

        avg_corr = np.mean(corrs) if corrs else 0
        return bool(avg_corr < threshold * 0.6)

    def _build_theme_families_fallback(
        self, analyzed: list[SectorDetail],
    ) -> list:
        """回退到硬编码 FAMILY_KEYWORDS 分组（聚类数据不足时使用）。"""
        from src.got.schemas import ThemeFamily

        family_members: dict[str, list[SectorDetail]] = {
            name: [] for name, _ in FAMILY_KEYWORDS
        }
        family_members["其他"] = []

        for sector in analyzed:
            frame_group = sector.frame_group or _build_frame_group(sector.name)
            if frame_group in family_members:
                family_members[frame_group].append(sector)
            else:
                family_members["其他"].append(sector)

        families = []
        for family_name, members in family_members.items():
            if not members or family_name == "其他":
                continue

            family_score = sum(m.strength_score for m in members) / len(members)
            active_count = sum(
                1 for m in members
                if m.lane_hint in ("mainline", "launch", "cooling", "exhausted")
            )
            family_resonance = active_count / len(members)

            if family_score > 70 and family_resonance > 0.5:
                theme_status = "主线核心"
            elif family_score > 60 and family_resonance > 0.3:
                theme_status = "主线扩散"
            elif family_score > 50:
                theme_status = "独立异动"
            else:
                has_rising = any(
                    m.trend_direction == "increasing" for m in members
                )
                theme_status = "修复观察" if has_rising else "高位降温"

            families.append(ThemeFamily(
                family_name=family_name,
                family_score=round(family_score, 1),
                family_resonance=round(family_resonance, 2),
                theme_status=theme_status,
                member_boards=[m.name for m in members],
                member_count=len(members),
            ))

        families.sort(key=lambda f: f.family_score, reverse=True)
        return families

    @staticmethod
    def _detect_family_crowding(analyzed: list[SectorDetail]) -> list[str]:
        """检测家族级拥挤信号。

        当同一 frame_group 内 ≥3 个板块的 overheat_severity > 0.3 → 拥挤信号。
        论文依据：Acharya & Marks (2019) — 因子拥挤导致流动性枯竭。

        返回警示信息列表，注入到 SectorContext.notes。
        """
        warnings: list[str] = []
        family_overheat: dict[str, list[str]] = {}  # frame_group → [板块名]

        for sector in analyzed:
            fg = sector.frame_group or "其他"
            severity = sector.overheat_severity or 0.0
            if severity > 0.3:
                family_overheat.setdefault(fg, []).append(
                    f"{sector.name}({severity:.2f})"
                )

        for family, members in family_overheat.items():
            if len(members) >= 3:
                warnings.append(
                    f"⚠️ 家族拥挤: [{family}] 有 {len(members)} 个板块过热 "
                    f"({', '.join(members[:5])})，追高风险显著"
                )

        return warnings
