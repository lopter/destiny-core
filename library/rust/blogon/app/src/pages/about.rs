// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: AGPL-3.0-only

use leptos::prelude::*;
use leptos_meta::Title;

use crate::components::NavBar;

// TODO: Render this from a markdown document so we don't have to
// recompile the site on changes, and fix the link to "My first post":
#[component]
pub fn Index() -> impl IntoView {
    view! {
        <Title text="About" />
        <NavBar />
        <main class="about">
            <p>
                r#"Hi, I am an open-source contributor with a heavy startup experience. I worked at large companies in the "Silicon Valley"."#
            </p>
            <p>
                "I take interest in both learning and teaching, writing readable and dependable code. I like writing, and at this time, I intend to tell you about " <a href="https://clan.lol/">Clan</a> ", a framework to manage a small, distributed, fleet of NixOS servers. " <a href="/blog/0002-fly-io-sidecars-and-extra-luggage">"My first post"</a> " goes towards how I used Nixpkgs to do some edge networking on fly.io."
            </p>
            <p>
                r#"The artwork on this site is realized by "# <a href="https://www.atelierpentosaurus.com/">"Atelier Pentosaurus"</a> " resident Hugues Opter."
            </p>
            <p>
                r#"Images: ⓒ Louis Opter, All rights reserved. Text: ⓒ Louis Opter, CC BY-SA 4.0. Bootstrap SVG icons: MIT License."#
            </p>
        </main>
    }
}
