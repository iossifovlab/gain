import { ComponentFixture, TestBed } from '@angular/core/testing';
import { FooterComponent } from './footer.component';

describe('FooterComponent', () => {
  let fixture: ComponentFixture<FooterComponent>;
  let element: HTMLElement;

  beforeEach(async() => {
    await TestBed.configureTestingModule({
      imports: [FooterComponent],
    }).compileComponents();

    fixture = TestBed.createComponent(FooterComponent);
    fixture.detectChanges();
    element = fixture.nativeElement as HTMLElement;
  });

  function linkNamed(name: string): HTMLAnchorElement {
    const links = Array.from(element.querySelectorAll('a'));
    return links.find(link => link.textContent?.trim() === name);
  }

  it('should name the Iossifov Lab and Cold Spring Harbor Laboratory', () => {
    const text = element.textContent.replace(/\s+/g, ' ');

    expect(text).toContain('Iossifov Lab');
    expect(text).toContain('Cold Spring Harbor Laboratory');
    expect(text).toContain('© 2019 Cold Spring Harbor Laboratory');
  });

  it('should link the Iossifov Lab to its website', () => {
    expect(linkNamed('Iossifov Lab').getAttribute('href')).toBe('https://iossifovlab.com/');
  });

  it('should link the MIT License to the LICENSE file of the repo', () => {
    expect(linkNamed('MIT License').getAttribute('href')).toBe(
      'https://github.com/iossifovlab/gain/blob/master/LICENSE'
    );
  });
});
