% SPDX-FileCopyrightText: 2017-2026 Louis Opter <louis@opter.org>
%
% SPDX-License-Identifier: GPL-3.0-only

\NeedsTeXFormat{LaTeX2e}
\ProvidesClass{dc-slides}[2026/12/04 destiny-core beamer slides]

\DeclareOption*{\PassOptionsToClass{\CurrentOption}{beamer}}
\ProcessOptions\relax

\LoadClass[xcolor=svgnames]{beamer}

\RequirePackage[T1]{fontenc}
\RequirePackage{arev}
\RequirePackage{tgbonum}
\RequirePackage{inconsolata}
\RequirePackage[fixlanguage]{babelbib}

\useoutertheme{infolines}
\setbeamertemplate{navigation symbols}{}
\setbeamertemplate{bibliography item}[text]
\setbeamerfont{footnote}{size=\tiny}

\colorlet{fgcolor}{White}
\definecolor{BeamerBlue}{HTML}{020AAD}
\definecolor{BeamerRed}{HTML}{D80111}
\setbeamercolor{structure}{fg=BeamerBlue}
\setbeamercolor{alerted text}{fg=BeamerRed}

% Underline the text of URL links (\href, \url), not internal links. The
% \vphantom puts the line at the same depth with and without descenders.
\AtBeginDocument{%
  \NewCommandCopy\dc@hyper@linkurl\hyper@linkurl
  \renewcommand*\hyper@linkurl[2]{%
    \dc@hyper@linkurl{\underline{\vphantom{y}#1}}{#2}%
  }%
}
