import { Component, DestroyRef, ElementRef, inject, OnInit, ViewChild, ChangeDetectionStrategy } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { UsersService } from '../users.service';
import { FormsModule } from '@angular/forms';

import { RouterModule, Router, ActivatedRoute } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';
import { environment } from '../../../environments/environment';
import { finalize, map, Observable, of, Subject, take } from 'rxjs';

@Component({
  selector: 'app-login',
  imports: [FormsModule, RouterModule],
  templateUrl: './login.component.html',
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: './login.component.css',
})
export class LoginComponent implements OnInit {
  @ViewChild('emailInput') private email!: ElementRef;
  @ViewChild('passwordInput') private password!: ElementRef;
  public responseMessage: string = '';
  public readonly environment = environment;
  public readonly resetPasswordUrl = `${environment.apiPath}/forgotten_password`;
  public isLoginPending = false;
  public activationStatus: '' | 'successful' | 'failed';

  private readonly loginEnded = new Subject<void>();

  private readonly usersService = inject(UsersService);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  private readonly destroyRef = inject(DestroyRef);

  public ngOnInit(): void {
    this.route.queryParamMap.pipe(
      map(params => params.get('activation_successful')),
      take(1)
    ).subscribe((status) => {
      if (status === null) {
        this.activationStatus = '';
      } else if (status === 'True') {
        this.activationStatus = 'successful';
      } else {
        this.activationStatus = 'failed';
      }
    });
  }

  public login(): void {
    if (this.isLoginPending) {
      return;
    }
    this.responseMessage = '';
    this.isLoginPending = true;
    const email = (this.email.nativeElement as HTMLInputElement).value;
    const password = (this.password.nativeElement as HTMLInputElement).value;
    this.usersService.loginUser(email, password).pipe(
      finalize(() => {
        this.isLoginPending = false;
        this.loginEnded.next();
      }),
      // A login that ends after the user left the page would reset the pipeline
      // state under a mounted editor, which does not read the state again. The
      // canDeactivate guard of the login route, waitForPendingLogin(), holds a
      // navigation until the login ends, so this cancels the login only when the
      // component is destroyed without the router. After POST /login succeeds,
      // loginUser() still completes the user_info request.
      takeUntilDestroyed(this.destroyRef)
    ).subscribe({
      next: () => {
        this.cleanInputs();
        this.router.navigate(['/single-annotation']);
      },
      error: (error: HttpErrorResponse) => {
        this.responseMessage = (error.error as {error: string})['error'] || 'Login failed!';
      }
    });
  }

  /**
   * Emit `true` once no login is pending: at once, or when the pending login
   * succeeds or fails. The login route uses this as its canDeactivate guard.
   * After a success, the navigation of `login()` replaces the one that waits.
   */
  public waitForPendingLogin(): Observable<boolean> {
    return this.isLoginPending ? this.loginEnded.pipe(take(1), map(() => true)) : of(true);
  }

  private cleanInputs(): void {
    (this.email.nativeElement as HTMLInputElement).value = '';
    (this.password.nativeElement as HTMLInputElement).value = '';
  }
}
