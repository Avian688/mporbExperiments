"""Shared figure style, matching the RTT figures in the OrbCC paper (orbtcpExperiments 4 and 5)."""
from contextlib import contextmanager
from functools import lru_cache
import math
from pathlib import Path
import re
import shutil

CDF_SIZE = (5, 2)
RTT_SIZE = (4.5, 1.2)
# Axes size of an RTT_SIZE figure. Multi-panel figures repeat it so every panel matches.
PANEL_SIZE = (.775 * RTT_SIZE[0], .77 * RTT_SIZE[1])
# One colour and marker per controller in every figure. OmegaPlus is plotted as MPOrb, so it takes Omega's style.
COLOURS = {
    'Omega': '#FF9500', 'OmegaPlus': '#FF9500', 'OmegaStartup': '#8B47A5', 'OmegaSlope04': '#1674D1',
    'OmegaFlat90': '#00876C', 'OmegaBoost10': '#AD6200', 'OmegaNonEdgeDisjoint': '#AD6200', 'Omega10': '#7851A9',
    'Alpha': '#00A3A3', 'Delta': '#6B3E26', 'OrbUncoupled': '#8C7300', 'OrbSingle': '#333333',
    'CubicUncoupled': '#845B97', 'LeoCCUncoupled': '#7E2F8E', 'SaTCPUncoupled': '#00B945',
    'OLIA': '#1674D1', 'BALIA': '#EB0909',
}
MARKERS = {
    'Omega': 'h', 'OmegaPlus': 'h', 'OmegaStartup': '*', 'OmegaSlope04': '<', 'OmegaFlat90': '>',
    'OmegaBoost10': 'X', 'OmegaNonEdgeDisjoint': 'p', 'Omega10': 'H', 'Alpha': '^', 'Delta': 'v',
    'OrbUncoupled': 'o', 'OrbSingle': 'd', 'CubicUncoupled': 'x', 'LeoCCUncoupled': 'D',
    'SaTCPUncoupled': 's', 'OLIA': 'x', 'BALIA': '_',
}
LATEX_CHARACTERS = {'%': r'\%', '&': r'\&', '#': r'\#', '_': r'\_', '<': '$<$', '>': '$>$', '≤': r'$\leq$',
                    '≥': r'$\geq$', '±': r'$\pm$', '·': r'$\cdot$', '−': '$-$', '×': r'$\times$',
                    '→': r'$\to$', '↔': r'$\leftrightarrow$', '–': '--', '—': '---'}


@lru_cache(maxsize=1)
def latex_available():
    if not all(shutil.which(tool) for tool in ('latex', 'dvipng')):
        return False
    from matplotlib.texmanager import TexManager
    try:
        TexManager.make_dvi('lp', 10)
    except (OSError, RuntimeError):
        return False
    return True


@contextmanager
def plot_style(cdf=False):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from cycler import cycler
    # These settings keep the appearance of the SciencePlots base style
    # without requiring an extra Python package.
    # Reference: github.com/garrettj403/SciencePlots
    # (src/scienceplots/styles/science.mplstyle).
    size = 'large' if cdf else 'medium'
    params = {
        'font.family': 'serif', 'mathtext.fontset': 'dejavuserif',
        'axes.prop_cycle': cycler(color=['#0C5DA5', '#00B945', '#FF9500', '#FF2C00', '#845B97', '#474747', '#9E9E9E']),
        'axes.linewidth': .5, 'grid.linewidth': .5, 'lines.linewidth': 1., 'lines.markersize': 4,
        'legend.frameon': False, 'axes.grid': False,
        'axes.labelsize': size, 'xtick.labelsize': size, 'ytick.labelsize': size,
        'axes.titlesize': 'medium', 'legend.fontsize': 'small',
        'text.latex.preamble': r'\usepackage{amsmath} \usepackage{amssymb}',
        'xtick.top': True, 'ytick.right': True,
    }
    for axis in ('xtick', 'ytick'):
        params.update({f'{axis}.direction': 'in', f'{axis}.major.size': 3,
                       f'{axis}.major.width': .5, f'{axis}.minor.size': 1.5,
                       f'{axis}.minor.width': .5, f'{axis}.minor.visible': True})
    with plt.style.context('default'), plt.rc_context(params):
        plt.rcParams['text.usetex'] = latex_available()
        yield


def latex_text(text):
    """Escape plain text outside math when LaTeX renders it. Safe to apply twice."""
    import matplotlib
    if not matplotlib.rcParams['text.usetex']:
        return text
    pieces = re.split(r'((?<!\\)\$.*?(?<!\\)\$)', text)
    for index in range(0, len(pieces), 2):
        pieces[index] = re.sub(r'\\.|[%&#_<>≤≥±·−×→↔–—]',
                               lambda match: LATEX_CHARACTERS.get(match[0], match[0]), pieces[index])
    return ''.join(pieces)


def panel_figure(plt, rows=1, columns=1, *, column_gap=.7, row_gap=.62, **kwargs):
    """Subplots whose panels each have the axes size of a single RTT_SIZE figure."""
    width, height = PANEL_SIZE
    total = columns * width + (columns - 1) * column_gap, rows * height + (rows - 1) * row_gap
    margin = .6  # Saving crops this to the labels and legend.
    size = total[0] + 2 * margin, total[1] + 2 * margin
    fig, axes = plt.subplots(rows, columns, figsize=size, squeeze=False, **kwargs)
    fig.subplots_adjust(left=margin / size[0], right=1 - margin / size[0],
                        bottom=margin / size[1], top=1 - margin / size[1],
                        wspace=column_gap / width, hspace=row_gap / height)
    return fig, axes


def errorbar(ax, x, y, yerr, *, color, marker, label=None, **kwargs):
    """Means with the paper's thin joining line and faded error bars."""
    container = ax.errorbar(x, y, yerr=yerr, color=color, marker=marker, label=label,
                            **{**dict(linewidth=.3, elinewidth=.75, capsize=2, capthick=.75), **kwargs})
    for artist in (*container.lines[1], *container.lines[2]):
        artist.set_alpha(.5)
    return container


def top_legend(axes, handles=None, *, columns=None, offset=.04):
    """Place one legend above the axes, on as few rows as fit within their width unless columns is given."""
    from matplotlib.lines import Line2D
    from matplotlib.transforms import ScaledTranslation

    axes = list(getattr(axes, 'flat', axes if isinstance(axes, (list, tuple)) else [axes]))
    fig = axes[0].figure
    if handles is None:
        found = {}
        for ax in axes:
            for handle, label in zip(*ax.get_legend_handles_labels()):
                found.setdefault(label, handle)
        handles = []
        # Controllers with error bars come before reference lines.
        for label, handle in sorted(found.items(), key=lambda item: not hasattr(item[1], 'lines')):
            line = handle.lines[0] if hasattr(handle, 'lines') else handle
            if isinstance(line, Line2D):
                key = Line2D([], [])
                key.update_from(line)
                key.set_linewidth(max(.75, line.get_linewidth()))
                line = key
            line.set_label(latex_text(label))
            handles.append(line)
    if not handles:
        return None
    boxes = [ax.get_position() for ax in axes]
    left, right = min(box.x0 for box in boxes), max(box.x1 for box in boxes)
    top = max(box.y1 for box in boxes)
    if any(ax.get_title() for ax, box in zip(axes, boxes) if box.y1 == top):
        offset += .2
    if len({round(box.x0, 3) for box in boxes}) > 1:
        offset += .1  # Clear the y labels between columns.
    position = fig.transFigure + ScaledTranslation(0, offset, fig.dpi_scale_trans)
    renderer = fig.canvas.get_renderer()
    limit = (right - left) * fig.bbox.width * 1.03

    def draw(count):
        return fig.legend(handles=handles, loc='lower center', bbox_to_anchor=((left + right) / 2, top),
                          bbox_transform=position, ncols=count, columnspacing=.9, handletextpad=.4,
                          handlelength=1.6, labelspacing=.15, borderaxespad=0, borderpad=0)

    if columns:
        return draw(columns)
    for rows in range(1, len(handles) + 1):
        legend = draw(math.ceil(len(handles) / rows))
        if rows == len(handles) or legend.get_window_extent(renderer).width <= limit:
            return legend
        legend.remove()


def wrap(text, lines):
    """Split a label into balanced lines without breaking inside math."""
    words = re.findall(r'(?:\$[^$]*\$|[^\s$])+', text)
    target = len(text) / lines
    result = ['']
    for word in words:
        if result[-1] and len(result) < lines and len(result[-1]) + len(word) / 2 > target:
            result.append(word)
        else:
            result[-1] = f'{result[-1]} {word}'.strip()
    return '\n'.join(result)


def finish_figure(fig):
    """Make text safe for LaTeX and keep y labels close to the height of their axes."""
    from matplotlib.table import Table
    from matplotlib.text import Text

    texts = fig.findobj(Text)
    for table in fig.findobj(Table):
        texts.extend(cell.get_text() for cell in table.get_celld().values())
    for text in texts:
        text.set_text(latex_text(text.get_text()))
    renderer = fig.canvas.get_renderer()
    for ax in fig.axes:
        label = ax.yaxis.label
        original = label.get_text()
        if not original or '\n' in original:
            continue
        for lines, size in ((1, None), (2, None), (2, 'small'), (3, 'small'), (3, 'x-small')):
            label.set_text(wrap(original, lines))
            if size:
                label.set_size(size)
            if label.get_window_extent(renderer).height <= 1.25 * ax.get_window_extent(renderer).height:
                break


def save_figure(fig, output, *, formats=('png', 'pdf')):
    output = Path(output)
    finish_figure(fig)
    for suffix in formats:
        fig.savefig(output.with_suffix('.' + suffix), dpi=300 if suffix == 'png' else 1080,
                    bbox_inches='tight', pad_inches=.02)
