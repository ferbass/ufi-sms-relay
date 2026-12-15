package main

import "testing"

func TestLinkify(t *testing.T) {
	cases := map[string]string{
		"plain <b> & text": "plain &lt;b&gt; &amp; text",
		"Acesse https://gov.br/x?a=1&b=2. Obrigado": `Acesse <a href="https://gov.br/x?a=1&amp;b=2" target="_blank" rel="noopener noreferrer">https://gov.br/x?a=1&amp;b=2</a>. Obrigado`,
		"veja www.vivo.com.br, ok":                  `veja <a href="http://www.vivo.com.br" target="_blank" rel="noopener noreferrer">www.vivo.com.br</a>, ok`,
	}
	for in, want := range cases {
		if got := string(linkify(in)); got != want {
			t.Errorf("linkify(%q)\n got %s\nwant %s", in, got, want)
		}
	}
}
